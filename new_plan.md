# OfflineHub: a simpler product

This started as a proposal. Most of it is now built. Section 12 says what is done and what is not.

## Decided

- **It is for everyone, from 8 to 88.** The first purpose is a useful tool when there is no internet.
- **Schools are one good use, not the only one.** We do not organise anything by class or age.
- **Extra hardware is a problem, so we say it up front.** The PC alone serves up to 8 people. More than that needs a router.
- **The admin and teacher pages link to a simple connection diagram.**
- **Updates always ask first.** The app says what is new and how big it is. Nothing downloads until the admin says yes.

## The short version

We **refocused, not rewrote**. The engine underneath was sound. The old screens exposed every part of it to people who did not care.

The product fits in one sentence: **turn one Windows PC into a library that any phone can open, with or without internet.**

It could serve a family during an outage, a village library, a clinic waiting room, a boat or a school.

## 1. What was wrong before the redesign

Before any changes, I ran the app with sample content and looked at it on a laptop size and a phone size.

**What visitors run into**

- There is no search box on the home page. A visitor must guess which card holds the answer.
- The big headline fills about half of a laptop screen before any content appears.
- Cards show technical text such as "Phi-4-mini 3.8B (~4.9 GB, recommended)" and "parameter count".
- Cards show "READY" and "ERROR" badges. Broken modules stay visible as grey "Unavailable" boxes.
- An Admin button sits on the visitor page.

**What the admin runs into**

- Content can be added in six ways: Quick Start, assistant models, map packs, country search, live Kiwix search and manual install.
- Quick Start alone lists 23 cards and is about four screens tall.
- The row of tabs on the Modules page does not fit, so it gets its own scrollbar.
- There are five admin pages, and one of them ("Services") is about freeing memory.
- Nothing answers the real question: **can people use this right now?**

**One content mistake I noticed.** "Wikipedia (English, Mini)" is described as "Top Wikipedia articles". It is actually the full article set in a short form, and it shows as 13.4 GB.

## 2. Connecting people

### The limits

- Windows Mobile Hotspot is widely reported to allow **only 8 devices** at once. ([Connectify](https://connectify.me/blog/virtual-router/windows-hotspot-device-limit))
- Windows normally starts the hotspot from an existing network connection. With no cable and no Wi-Fi at all, it may refuse to start. ([allthings.how](https://allthings.how/turn-windows-11-pc-into-a-mobile-hotspot))
- Our fallback method does not work on many modern Wi-Fi cards. This development PC reports "Hosted network supported: No".

I have not tested the first two points here. **We should test both first.**

### A router is often already there

Losing the internet does not switch off a router's Wi-Fi. Most homes and schools already own one. Buying hardware is only needed where there is no router at all.

A router also avoids the second limit, because the PC's hotspot is not used.

### The diagram for the admin and teacher pages

```
  UP TO 8 PEOPLE: only the PC

       [ phone ]        [ phone ]
             \            /
              \  Wi-Fi   /
          [ PC running OfflineHub ]


  MORE THAN 8 PEOPLE: use a router

     [ phone ]   [ tablet ]   [ laptop ]
           \          |          /
            \       Wi-Fi       /
                 [ ROUTER ]
                      |
                      |  network cable
                      |
          [ PC running OfflineHub ]

  The router does not need internet.
```

The steps printed under the diagram:

1. Plug the PC into one of the router's numbered ports, not the "Internet" port.
2. Turn the PC's own hotspot off.
3. Everyone joins the router's Wi-Fi, not a "guest" network.
4. Scan the library code, or type the address the app shows.

In the app this becomes a clear drawing, not text characters.

### Where we tell people

| Place | What it says |
| --- | --- |
| Download page and README | "Up to 8 people with just the PC. More need a router." |
| First run | The app asks how many people will connect |
| Admin home | "More than 8 people? See how to connect a router" |
| Teacher corner | The same link, with the same diagram |
| While the hotspot runs | "6 of 8 places used", using the limit Windows reports |

The exact number is read from Windows where possible, so we do not guess.

### What the code does for router use

- The installer already lets the app through the firewall on any network.
- The app now picks the address that matches the way you connect people.

## 3. The assistant cannot serve a crowd

The assistant answers one person at a time. On a laptop processor, Phi-4-mini writes roughly 3 to 5 tokens each second ([published figures](https://huggingface.co/tonythethompson/Phi-4-Mini-Instruct-CPU-INT4-ONNX)). My rough arithmetic says a short answer takes about a minute. Thirty people asking once would wait about half an hour.

So the assistant should be an **optional helper**. It should not be the headline feature.

## 4. How others build this

| Project | What it is | Worth borrowing | Worth avoiding |
| --- | --- | --- | --- |
| [Kiwix Hotspot](https://github.com/offspot/overview) | A ready Raspberry Pi image | A page that opens by itself on joining, showing one grid of content | Content is chosen on a separate website |
| [Internet-in-a-Box](https://github.com/iiab/iiab-admin-console/blob/master/roles/console/files/help/InstContent.rst) | A Linux server with many services | "Quick Pick" presets that show total size, plus copying from USB | [Menus flooded by hundreds of items](https://github.com/iiab/iiab/issues/4192) |
| [RACHEL](https://worldpossible.org/pages/main-faqs) | A box with chosen school content | Teachers upload their own files; start small | A long list of separate modules |
| [Kolibri](https://kolibri.readthedocs.io/en/latest/learn.html) | A learning platform, also for Windows | Teacher-made lessons; asking "will it fit?" [before import](https://tomiwao.com/work/kolibri-content-import) | Accounts and classes to manage |
| [SolarSPELL](https://solarspell.org/our-digital-libraries) | A curated library in a solar box | Local content, in formats every device opens | It depends on a team of curators |
| [Project N.O.M.A.D.](https://github.com/Crosstalk-Solutions/project-nomad) | A dashboard of many apps on Linux | A first-run wizard with curated collections | An app store; [users call setup unfriendly](https://news.ycombinator.com/item?id=47476821) |
| [fyr](https://hexagon.56k.guru/posts/fyr/) | One small server program | **One search box** across everything; a read-only kiosk mode | It needs Docker |
| [Zimi](https://github.com/epheterson/zimi) | A modern reader for Kiwix files | One search; friendly sections like dictionary and books | A very large feature set |
| [Lastbook](https://github.com/Immortal-Protocols/lastbook) | A desktop survival library | First run picks a small pack and enables AI only if the PC can | It is built around survival content |

**Where we can win.** Most of these need Linux, Docker or a Raspberry Pi. Someone with one Windows PC and no technical skill is poorly served. That is our space.

**What we should not rebuild.** Kolibri already does courses, quizzes and progress tracking well. A school that wants those should run Kolibri.

## 5. What studies in schools say

We found evidence from schools, not from homes or communities.

- In one SolarSPELL survey, about 61% of teachers used it weekly or more. About 34% said "not often". ([study](https://www.mdpi.com/2071-1050/12/16/6636))
- A follow-up paper links that low use partly to teachers feeling unsure of the tool. ([paper](https://jl4d.org/index.php/ejl4d/article/download/1006/1007/10883))
- In South Sudan, teachers reported daily use and valued the downloadable textbooks. Training local teachers also mattered. ([study](http://www.jite.org/documents/Vol23/JITE-IIPv23Art014Farrell10760.pdf))
- World Possible advises winning one or two teachers first. Replacing photocopies is a good early win. ([FAQ](https://worldpossible.org/pages/main-faqs))
- In a Kolibri test in The Gambia, people missed folders and search, and found some names unclear. ([write-up](https://blog.learningequality.org/why-we-test-before-we-implement-the-story-of-kolibri-in-the-gambia-ebdc0aa96eeb))

My reading of this: people use what they can find without training. Local material gives them a reason to come back.

## 6. The product

### Three roles, one job each

| Role | Their job | What they never see |
| --- | --- | --- |
| Visitor | Find something and read it | Models, modules, file sizes, errors |
| Teacher | Share their own material with a group | Network and storage settings |
| Admin | Make sure it works | Choices the app can make for them |

"Teacher" also covers a librarian, a group leader or a parent.

### Five rules for every screen

1. Search always comes first.
2. Use everyday words, never "module", "ZIM" or "MBTiles".
3. If the app can decide, it decides.
4. Never show visitors something that is broken.
5. A child of 8 and an adult of 88 can both use it.

The last rule means large text, big buttons, plain words and no hidden menus.

### Visitor home

- One search box covers encyclopedias, books, documents, maps and shared files together.
- Tiles are named after what a person wants to do. A tile only appears when there is content behind it.
- Sets shared by a teacher sit above the tiles.
- Text size and language can be changed on every page.

### Admin home

- It answers one question first: can people use this right now?
- It shows the join poster, with one QR code for the Wi-Fi and one for the library.
- It links to the router diagram and counts the places used on the hotspot.
- It lists updates with their size, and waits for a yes.

The admin now has four pages: Home, Content, Help and Settings.

### First run

1. **Which language do you read?**
2. **Which country are you in?** This picks your map.
3. **How many people will connect at once?**

The app then proposes a collection that fits the free disk space.

### Teacher corner

- The admin sets a short PIN. Without one, the teacher corner stays off.
- A teacher adds PDFs, text files, pictures, videos or sound files.
- They can also pick articles from the library.
- The set appears on the visitor home page, with its own QR code.

Visitors need **no accounts**. This is the main thing that keeps us simpler than Kolibri.

## 7. Collections

Sizes below were read from the Kiwix catalogue on 23 December 2026. They change with each new release, so the app reads them live. Maps and the helper are extra.

| Language | Essentials | Full library |
| --- | --- | --- |
| English | 4.3 GB, 4 items | 28.8 GB, 10 items |
| Spanish | 2.4 GB, 4 items | 17.7 GB, 9 items |
| French | 2.5 GB, 3 items | 30.3 GB, 9 items |
| German | 3.4 GB, 4 items | 20.6 GB, 9 items |

Essentials holds an easy encyclopedia, a children's encyclopedia where one exists, health articles and a dictionary. The full library adds a larger Wikipedia, books, textbooks, a travel guide and PhET where available.

Health pages are for reference. They do not replace a doctor.

## 8. How downloads and updates work

This was the weakest part before. Each kind of content now has one clear source.

| Content | Where it comes from | How it stays current |
| --- | --- | --- |
| Encyclopedias and books | The Kiwix catalogue | The app asks for the newest file each time |
| Country and world maps | Cut from the Protomaps daily build | A refresh is offered after 90 days |
| Helper model | Hugging Face, one tested version | It moves only when the content list says so |
| Collections | A small content list on GitHub | The app reads it once a day when online |

**How files are checked.** Kiwix and Hugging Face publish a checksum for every file, and the app compares it. A file that fails is thrown away. Maps have no published checksum, because the app builds them itself.

**How an update works.** The app looks for news once a day when it has internet. It only lists what is new and how big it is. The old version keeps working until the new one has arrived and passed its check.

**What the content list does.** It names what belongs in each collection. It can add new Kiwix items without a new app release. It cannot point the app at any other website. The app ships with a copy, so this works offline too.

For remote changes to arrive, `content-list.json` must be on the `master` branch on GitHub.

**Why not just "latest" everywhere?** A new helper model can be slower or behave differently. So we try it first, then change one line in the content list.

## 9. Problems found and fixed

| Problem | Effect |
| --- | --- |
| A resumed download could continue with a newer file | The result was damaged |
| Every download left a second copy on disk | It used twice the space |
| Downloads were not checked | A bad file could be installed |
| An update removed the old version first | A failed update left nothing |
| The world map file was gone from Google Drive | That download failed for everyone |
| Search wanted every word of a question to match | The helper often found no local article |
| Accented words were cut in two | Spanish, French and German questions matched badly |
| "Wikipedia (Mini)" was described as top articles only | The admin expected a much smaller file |
| Map tiles got lost when asked for together | Parts of a map stayed blank |
| The helper carried on past its answer | It made up questions and copied excerpts |
| The helper held up the app while reading a question | Admin pages stalled for about ten seconds |
| Start with Windows saved the wrong program path | The app could fail to start after sign-in |

## 10. What was removed or hidden

| Before | Now |
| --- | --- |
| 23 Quick Start cards | Two collections, with single items under More options |
| Three assistant models to choose from | One button picks for you, with a choice under More options |
| Six map packs and a country list | Your country is offered first, plus a world overview |
| Services page | Gone, memory is freed automatically |
| Modules and Hotspot pages | Folded into Content and Home |
| Admin button on the visitor page | Small links at the bottom |
| Ready and error badges for visitors | Broken content is hidden from visitors |

## 11. Order of work

| Step | What we do | How we know it worked |
| --- | --- | --- |
| 0 | Test the hotspot with no network, and count how many phones join | We know the real limits |
| 1 | Router notice, diagram and correct address | A new admin connects a router using only the app |
| 2 | New visitor home with combined search | A first-time visitor reaches an article in two taps |
| 3 | New admin home, three-question setup, collections | Setup to first phone takes under 15 minutes, excluding downloads |
| 4 | Teacher corner | Someone publishes a set without help |
| 5 | Optional assistant, answering from shared files | It runs without slowing the library |
| 6 | Copy a whole library to another PC by USB | The second PC needs no internet |

**Not planned:** visitor accounts, quizzes, grades, an app store or a message board.

## 12. Where we are

| Step | State | Still to check with real hardware |
| --- | --- | --- |
| 0 | Not done | Needs a PC with no network and several phones |
| 1 | Built | Connect through a real router |
| 2 | Built | Watch a child and an older adult use it |
| 3 | Built | Time a first setup on a fresh PC |
| 4 | Built | Ask a teacher to make a set |
| 5 | Built | Measure answer speed on a modest laptop |
| 6 | Built | Carry a USB stick to a second PC |

Two ideas are not built yet. A page that opens by itself on joining the Wi-Fi would save typing. Switching the assistant to llama.cpp would open up newer models. A newer small model such as Gemma 4 E2B did well in [one small outside test](https://aitoollabs.dev/posts/best-small-llm-for-cpu/).

## 13. Questions for you

1. The helper is now on for everyone, with a switch for teachers only or off. Is that the right default?
2. The app speaks English, Spanish, French and German. Which language should come next?
3. Can two people, one young and one older, try it for us?
