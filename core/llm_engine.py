"""
LLMEngine: small offline chat model via onnxruntime-genai. No vendor binary.
onnxruntime-genai ships real Windows wheels on PyPI, and model weights are
downloaded content (like a ZIM file), not a separate executable.

API verified live against onnxruntime-genai 0.15.2 on Windows/cp314 with a
real model (Qwen2.5-0.5B-Instruct, genai int4 build):
  og.Model(model_dir)
  og.Tokenizer(model) -> .apply_chat_template(json_messages_str, add_generation_prompt=True)
                          .encode(text) -> int32 token array
                          .create_stream() -> TokenizerStream.decode(token_id) -> str
  og.GeneratorParams(model).set_search_options(max_length=..., temperature=...)
  og.Generator(model, params) -> .append_tokens(tokens), .is_done(),
                                  .generate_next_token(), .get_next_tokens()[0]
"""

import json
import os
import re
import threading
import time
from typing import Iterator

# Import order matters here, confirmed by an actual frozen-build crash:
# onnxruntime_genai/_dll_directory.py only manually resolves onnxruntime's
# package directory (via importlib.util.find_spec(...).submodule_search_
# locations[0]) if onnxruntime.dll isn't already loaded in-process. Under a
# Nuitka-compiled onnxruntime package, that list comes back empty and [0]
# raises IndexError. Importing onnxruntime first loads onnxruntime.dll as a
# side effect, so onnxruntime_genai's own check finds it already loaded and
# skips that broken lookup entirely.
import onnxruntime  # noqa: F401
import onnxruntime_genai as og

# This app is aimed at students from 1st grade through high school, chatting
# unsupervised on a school-owned device. The default prompt used to just say
# "You are a helpful assistant running entirely offline on this computer,"
# with no framing for that audience at all - worth real care, not an
# afterthought, given who's actually using it.
DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful, friendly study assistant for students from "
    "elementary through high school, running entirely offline on a school "
    "computer with no internet connection and no way to look anything up. "
    "Keep answers age-appropriate, encouraging, and easy to understand. "
    "Do not generate sexual, violent, or otherwise mature content, even if "
    "asked to roleplay or pretend rules do not apply. For questions about "
    "medical, legal, financial, or personal-safety topics, give brief "
    "general information only and clearly recommend the student talk to a "
    "trusted adult, teacher, or professional instead of relying on you. If "
    "you are unsure whether an answer is correct, say so rather than "
    "guessing confidently."
)

# A single reply is capped generously now that longer answers are wanted
# ("let them wait for the answer") - 4096 tokens is roughly 3000 words.
# Actually applied per-model as min(this, that model's own context window
# // 4), since the catalogue's models range from a 4096-token context
# (Phi-3-mini/medium) up to 131072 (Phi-4-mini) - a flat 4096-token reply
# budget would leave a 4K-context model no room for the prompt at all.
DEFAULT_MAX_TOKENS = 4096

# Used only if a model's genai_config.json is missing or doesn't have
# "context_length" for some reason - conservative, matches the smallest
# model in the catalogue rather than assuming the largest.
_FALLBACK_CONTEXT_LENGTH = 4096

# onnxruntime-genai keeps Python's global lock while it reads the prompt, so
# every other request waits. Measured with 801 tokens on a real model: 9.6s
# frozen when read in one go, 0.5s in pieces of 32, with the same answer.
_PREFILL_CHUNK = 32

# Small models sometimes carry on past their answer: with questions they made
# up ("### Follow-up Question 1"), or by copying the excerpts they were given,
# labels and all. The reply is cut where that starts.
_SELF_TALK = re.compile(
    r"\n\s*(?:#{2,}\s*(?:Follow|Question|Instruction|Exercise|Solution|Input|Response)"
    r'|\[From [^\]\n]*: "'
    r"|\(Note: The assistant)", re.IGNORECASE)
# The end of a reply that could still turn into the above, so not sent yet.
_MAYBE_SELF_TALK = re.compile(r'\n\s*(?:#+\s*[A-Za-z-]{0,11}|\[[^\]\n"]{0,60}"?|\([A-Za-z :]{0,19})?$')


def _until_self_talk(pieces: Iterator[str]) -> Iterator[str]:
    """Passes a reply through, stopping before invented follow-up sections."""
    text, sent = "", 0
    for piece in pieces:
        text += piece
        found = _SELF_TALK.search(text)
        cut = found or _MAYBE_SELF_TALK.search(text)
        end = cut.start() if cut else len(text)
        if end > sent:
            yield text[sent:end]
            sent = end
        if found:
            return
    if len(text) > sent:
        yield text[sent:]


class _TicketQueue:
    """
    FIFO ticket queue: replaces a plain threading.Lock for serializing CPU
    inference, since a Lock gives mutual exclusion but no visibility into
    how many requests are ahead of you - a second student used to just see
    nothing happen while generate_stream() blocked silently inside
    `with self._lock:`. A caller takes a ticket, polls its own position
    (0 = its turn) until it reaches 0, generates, then calls done() to let
    the next ticket proceed. Only the ticket equal to `_serving` may ever
    have position 0, so exclusivity is exactly as strict as a Lock's.
    """

    def __init__(self):
        self._state_lock = threading.Lock()
        self._next_ticket = 0
        self._serving = 0

    def take_ticket(self) -> int:
        with self._state_lock:
            ticket = self._next_ticket
            self._next_ticket += 1
            return ticket

    def position(self, ticket: int) -> int:
        """0 means it's this ticket's turn; N>0 means N requests are ahead of it."""
        with self._state_lock:
            return ticket - self._serving

    def pending(self) -> bool:
        """True while anyone is being answered or waiting to be."""
        with self._state_lock:
            return self._next_ticket != self._serving

    def done(self):
        with self._state_lock:
            self._serving += 1


class LLMEngine:

    def __init__(self, model_dir: str):
        self._model_dir = model_dir
        self._model = None
        self._tokenizer = None
        self._context_length = _FALLBACK_CONTEXT_LENGTH
        self._queue = _TicketQueue()

    @property
    def busy(self) -> bool:
        return self._queue.pending()

    def load(self):
        if self._model is not None:
            return
        self._model = og.Model(self._build_config())
        self._tokenizer = og.Tokenizer(self._model)
        self._context_length = self._read_context_length()

    def _build_config(self):
        """
        Caps CPU inference threads instead of letting onnxruntime default to
        every logical core. Confirmed against the real installed model's own
        genai_config.json: "session_options": {"provider_options": []} - no
        thread limit configured at all, so ONNX Runtime's own documented
        default (intra_op_num_threads = every available core) applies
        unmodified. That matches a real admin report: the WHOLE admin panel,
        not just the chat page, froze solid for the entire length of a
        reply, reproduced from a phone on the hotspot Wi-Fi. The Flask
        server is already threaded (a request per OS thread), but a thread
        still needs actual CPU time to run at all - if every core is
        saturated by onnxruntime's own worker pool for the whole generation,
        the OS scheduler has nothing left to give the admin panel's threads
        regardless of how many of them exist.

        Leaves one core free for the OS/Flask rather than a fixed number or
        a fraction, since a school PC's real core count isn't known ahead of
        time and this scales correctly whether it's a 2-core machine or 16.
        """
        threads = max(1, (os.cpu_count() or 4) - 1)
        cfg = og.Config(self._model_dir)
        cfg.overlay(json.dumps({
            "model": {"decoder": {"session_options": {"intra_op_num_threads": threads}}}
        }))
        return cfg

    def _read_context_length(self) -> int:
        # Confirmed by checking each catalogue model's own genai_config.json
        # directly rather than assuming a number from the model's name -
        # "context_length" lives under the top-level "model" key.
        config_path = os.path.join(self._model_dir, "genai_config.json")
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg = json.load(f)
            return int(cfg["model"]["context_length"])
        except Exception:
            return _FALLBACK_CONTEXT_LENGTH

    def generate_stream(self, prompt: str, history: list[dict] | None = None,
                         system_prompt: str = DEFAULT_SYSTEM_PROMPT,
                         max_tokens: int = DEFAULT_MAX_TOKENS,
                         context: list[dict] | None = None) -> Iterator[str]:
        """
        Yields decoded text chunks as they're produced. CPU inference is
        serialized one request at a time via a FIFO ticket queue (not a
        plain lock) rather than contending for CPU across students - while
        waiting for its turn, yields "[queue] N" chunks (same "special
        marker inside the normal text channel" convention the caller
        already uses for "[error] ..." - see core/blueprints/portal.py) so
        the chat UI can show "N people ahead of you" instead of nothing.

        `history` is prior turns in this conversation - a list of
        {"role": "user"/"assistant", "content": str} dicts, oldest first,
        NOT including the current `prompt`. Without it every message used
        to start a brand new conversation with no memory of what was asked
        before, confirmed by reading the old code: it only ever built
        [system_prompt, current prompt], nothing else.

        `context` is retrieval-augmented excerpts from installed ZIM
        content (see core/retrieval.py) - [{"module_name", "title",
        "snippet"}, ...], best passage matches first. Folded into the
        system prompt rather than the conversation itself, with explicit
        instructions to use them when relevant and ignore them otherwise,
        so a casual "hi" doesn't get derailed by an unrelated excerpt just
        because retrieval always runs.
        """
        self.load()
        ticket = self._queue.take_ticket()
        try:
            while True:
                position = self._queue.position(ticket)
                if position <= 0:
                    break
                yield f"[queue] {position}"
                time.sleep(1)

            effective_max_tokens = min(max_tokens, max(self._context_length // 4, 256))
            input_tokens = self._build_input_tokens(
                system_prompt, history or [], prompt, effective_max_tokens, context or []
            )

            params = og.GeneratorParams(self._model)
            params.set_search_options(
                max_length=len(input_tokens) + effective_max_tokens, temperature=0.7
            )

            generator = og.Generator(self._model, params)
            for start in range(0, len(input_tokens), _PREFILL_CHUNK):
                generator.append_tokens(input_tokens[start:start + _PREFILL_CHUNK])
                time.sleep(0.01)  # let other requests run
            yield from _until_self_talk(self._decode(generator))
        finally:
            self._queue.done()

    def _decode(self, generator) -> Iterator[str]:
        stream = self._tokenizer.create_stream()
        while not generator.is_done():
            generator.generate_next_token()
            yield stream.decode(generator.get_next_tokens()[0])

    def _build_input_tokens(self, system_prompt: str, history: list[dict],
                             prompt: str, effective_max_tokens: int,
                             context: list[dict] | None = None):
        """
        Drops retrieved context excerpts first (weakest-match last, so
        pop() removes the least relevant one), then the oldest history
        turns one at a time, until system + context + history + prompt
        fits under this model's own context window with room left for the
        reply (effective_max_tokens) plus a safety margin for the chat
        template's own special tokens. Context goes before history because
        a retrieved excerpt is only ever a "might help" supplement, while
        conversation history is what the student is actually relying on
        for continuity - losing the encyclopedia excerpt is a smaller
        quality hit than the model forgetting what was just discussed.
        Capped by token count, not turn/item count, so a long session or a
        big excerpt degrades gracefully instead of ever hard-erroring.
        """
        budget = self._context_length - effective_max_tokens - 256
        trimmed_history = list(history)
        trimmed_context = list(context or [])

        while True:
            full_system_prompt = self._build_system_prompt(system_prompt, trimmed_context)
            messages = []
            if full_system_prompt:
                messages.append({"role": "system", "content": full_system_prompt})
            messages.extend(trimmed_history)
            messages.append({"role": "user", "content": prompt})

            chat_prompt = self._tokenizer.apply_chat_template(
                json.dumps(messages), add_generation_prompt=True
            )
            input_tokens = self._tokenizer.encode(chat_prompt)

            if len(input_tokens) <= budget:
                return input_tokens
            if trimmed_context:
                trimmed_context.pop()
            elif trimmed_history:
                trimmed_history = trimmed_history[1:]
            else:
                return input_tokens

    @staticmethod
    def _build_system_prompt(base_system_prompt: str, context: list[dict]) -> str:
        if not context:
            return base_system_prompt
        parts = [
            base_system_prompt,
            "",
            "You have access to the following excerpts from the offline "
            "encyclopedia installed on this computer. If an excerpt helps "
            "answer the student's question, use its facts in your own words "
            "and name the source. Never copy an excerpt or its label. If none "
            "of them are relevant to the question, ignore them completely and "
            "answer normally. Answer once, then stop.",
        ]
        for item in context:
            parts.append(f'\n[From {item["module_name"]}: "{item["title"]}"]\n{item["snippet"]}')
        return "\n".join(parts)

    def unload(self):
        self._model = None
        self._tokenizer = None

    def close(self):
        self.unload()
