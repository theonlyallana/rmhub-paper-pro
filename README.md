# rmhub

A free, self-hosted companion for the **reMarkable Paper Pro**, run from your own computer over the USB cable.

- **Back up** every note, with its folder and older versions, however long ago you opened it.
- **Learn by handwriting:** flashcards with spaced repetition, worked problems marked step by step, and a log of your mistakes.
- **Ask an AI from the tablet:** write a request in a notebook and get pages back.
- **Send** Word, Markdown, pictures and PDFs to the tablet, or make a linked year planner.
- **Optional, with developer mode:** move and rename notes from your computer, and restore the whole tablet.

> **This is an unofficial hobby project.** It is not made, endorsed or supported by reMarkable, Anthropic or xAI. reMarkable and Paper Pro are trademarks of reMarkable AS. There is no warranty: keep your own copies of anything that matters.

## What has been tested

One reMarkable Paper Pro (software build 20261028104944), one Windows PC with Python 3.13, in December 2026. The other reMarkable models, macOS and Linux have not been tried.

| | |
| --- | --- |
| Works on that tablet | backup, restore, restore point, full restore after a wipe, moving and renaming, flashcard reviews marked by pen, AI Inbox, sending Word files, editable notebooks, year planner, explainers of handwritten notes |
| Only tested with a simulated tablet or a stand-in AI | `auto` starting when the tablet connects, `practice`, `mark`, `cards`, `sync --ai`, `mistakes`, `make`, `trash`, `undo`, and the connections that use an API key |

It relies on parts of the tablet that reMarkable can change in any update.

## Set up

1. Install Python 3.10 or later, download this repository, and run this in its folder:
   ```
   py -m venv .venv                          # Windows
   .venv\Scripts\python -m pip install .
   .venv\Scripts\rmhub --help
   ```
   On macOS or Linux: `python3 -m venv .venv && .venv/bin/pip install .`, then `.venv/bin/rmhub --help`.

   The examples below say `rmhub`. Type the full `.venv\Scripts\rmhub`, or activate the environment first.
2. On the tablet, turn on **Settings > Storage > USB web interface**. Plug it in and unlock it.
3. Try `rmhub backup`. It only reads from the tablet.

Everything rmhub saves is in `.rmhub` in your home folder.

## AI features and your data

Backup, restore, the planner and your own flashcards need no AI. For the rest, choose a provider with `--provider`, or set `RMHUB_PROVIDER`. You need your own key, and the provider bills you:

| Provider | Set this environment variable |
| --- | --- |
| `claude` (default) | `ANTHROPIC_API_KEY`, from the [Claude Console](https://platform.claude.com/) |
| `grok` | `XAI_API_KEY` |
| `openai-compatible` | `RMHUB_OAI_BASE_URL` and `RMHUB_OAI_MODEL`. This also covers models on your own computer, e.g. Ollama at `http://localhost:11434/v1` |

Keys are read from the environment and never saved. rmhub sends the provider only what a command needs: the written pages of the note you name, the pages of AI Inbox, or the answers you wrote. Nothing else leaves your computer, and rmhub collects nothing.

AI answers, solutions and marks can be wrong.

## Flashcards

Each review is a PDF. Write your answer, tap *Answer* with a finger, mark Again, Hard, Good or Easy with the pen, then tap *Next*. The pen only writes; buttons need a finger. SM-2 spaced repetition decides what is due.

```
rmhub new "Orbital mechanics" --topic "orbital mechanics for a beginner" -n 25
rmhub new "Lecture 4" --text lecture4-notes.txt --provider grok
rmhub import-csv "Orbital mechanics" examples/orbital-mechanics.csv     # or bring your own cards (front,back,tags)

rmhub review "Orbital mechanics" --upload          # first review onto the tablet
# ...study on the tablet, mark one box per card...
rmhub sync "Orbital mechanics"                     # read marks, schedule, upload tomorrow's review
rmhub status "Orbital mechanics"
```

Unmarked or double-marked cards are listed and stay due; they are never guessed.

### Cards from your own handwriting

```
rmhub cards "Wave Motion" --upload      # reads the note in your backup and writes up to 10 cards
```

Run it again after you write more: it adds new cards and keeps your progress. It also lists anything in the notes that looks wrong. Only that note's written pages are sent, at most 12 at a time (`--pages 1-12`).

### Have the AI mark your written answers

Write your answers on the question pages, then:

```
rmhub sync "Orbital mechanics" --ai                # marks what you wrote and sends a feedback page
rmhub mistakes "Orbital mechanics" --upload        # the cards you last got wrong, with room to try again
```

Your own mark in a box always counts. If you wrote an answer but marked no box, the AI's grade is used: correct is Good, partly right is Hard, wrong is Again. Writing it can't read stays due. Only question pages you wrote on are sent.

## Get one of your notes explained

```
rmhub explain "Wave Motion"                       # after writing the note, with the tablet plugged in
rmhub explain "Wave Motion" --pages 2-3           # only part of it
```

rmhub fetches the latest copy of the note, sends its written pages to the AI, and puts a short PDF in the same folder on the tablet: the main idea, the key terms, a few diagrams, and anything in the note that looks wrong. Circle a word, or put a question mark beside it, to have it explained first. Nothing is made unless you run the command.

The main equation gets special care: it is typeset large, each part has a colour and a number, and the same number marks that part in the picture, in the sentence that reads the equation aloud, and in the steps that build it up part by part. The numbers matter because the tablet shows colours dull. A short example with numbers follows where that helps.

Maths is typeset from LaTeX on every page rmhub makes: explainers, answers, flashcards, practice and marking. Your own cards and Markdown files can use it too: `$x^2$` in a sentence, `$$\frac{a}{b}$$` on a line of its own.

The AI only describes each diagram. rmhub draws it, working out curves, flows and vector fields from their formulas, and then shows the drawings to the AI once so it can correct them. That makes two requests per explainer. The explanation and the diagrams can still be wrong, so check anything that looks odd. PDFs are also kept in `explainers` in the rmhub folder.

## Work through problems by hand

```
rmhub practice "quadratic equations" -n 4 --level hard   # fresh problems, two squared pages each
rmhub practice "Wave Motion"                      # from your own note of that name
rmhub mark                                           # marks each step of what you wrote
rmhub practice --mistakes                            # fresh problems on what you got wrong
rmhub mistakes --upload                              # one log: practice and every deck
```

The sheet never shows the solutions. `mark` finds it in any folder, sends only the pages you wrote on, and puts a marked copy in AI Outbox (or the top folder) that shows the first wrong step and the worked solution. A mistake stays in the log until you solve a new problem on the same point. New problems on a topic also bring back old mistakes that fit it.

If a note in your backup has the topic's name, its written pages are sent so the problems match it; `--no-note` turns that off. The AI writes the solutions as well as the marks, and both can be wrong, so check anything that looks odd.

## Back up the whole tablet

```
rmhub backup                                   # to ~/.rmhub/backup
rmhub backup --dest "D:\reMarkable backup"     # or anywhere else, e.g. a folder Google Drive syncs
```

- `library/` mirrors your tablet's folders. Each document is saved as a PDF to read anywhere and as an editable `.rmdoc`.
- `versions/` keeps the older copy each time a document changes.
- Documents you delete on the tablet stay in the backup.
- Only changed documents are downloaded again. `--full` downloads everything.
- If a document fails (very large ones can), it is listed, the rest carry on, and the next run tries it again.

### Keep the PC copy current by itself (Windows)

```
rmhub auto on        # back up each time the tablet connects
rmhub auto           # is it on, when did it last run, what changed
rmhub auto off
```

It covers every note, however old, unlike reMarkable's own sync, which without Connect stops for notes not opened in 50 days. It starts when Windows reports a new network connection, which is how the tablet appears over USB, and ignores every other network. If the tablet is asleep or locked, it keeps trying quietly for 10 minutes. It runs without a window, on battery too, while you are signed in to Windows. Run `rmhub auto on` again if you move the rmhub folder.

Open `Library.html` in the backup folder to browse all your notes, newest first.

### Make a restore point

```
rmhub restore-point              # downloads and checks every note, then writes one file
```

It refuses to write the file if any note is missing, damaged or has the wrong number of pages. Copy it to another drive too. It holds every note and folder, but not tablet settings, custom templates or the trash.

### Manage the tablet's folders from the PC (developer mode only)

> **Turning on [developer mode](https://developer.remarkable.com/documentation/developer-mode) erases everything on the tablet and weakens its security.** Read reMarkable's page first. Make a restore point, check that it finished without errors, and copy it to another drive. You do this at your own risk, and you don't need it for anything else here.

Afterwards:

```
rmhub tablet-setup                              # once; asks for the tablet's password
rmhub tablet-check                              # changes nothing
rmhub restore-all --only "Uni/Optics"          # try one note first
rmhub restore-all                               # then the rest, from the newest restore point
rmhub verify                                    # compares every note with the restore point
rmhub tree
rmhub move "Uni/Optics" "Reading list" --to "Archive"
rmhub rename "Uni/Optics" "Light and lenses"
rmhub trash "Old note"
rmhub undo                                      # reverses the last change; repeat to go further back
```

`tablet-setup` gives this PC its own key, in `~/.rmhub/ssh`. Anyone who has that file can open the tablet over its cable. `restore-all` only adds what is missing. Restore before you pair the tablet with reMarkable's cloud, which may hold older copies; `restore-all` names any it finds. Nothing here deletes a note: `trash` uses the tablet's own trash. Each change restarts the tablet's app, so close open notes first.

To leave developer mode, use Settings > Help > Recovery in the reMarkable Windows app ([steps](https://support.remarkable.com/articles/Knowledge/Software-recovery)).

What USB can and can't do: it copies any note to the PC, and it can add new documents or a restored copy to the tablet. Without developer mode it can't move, rename, delete or replace a note on the tablet, or create folders. Do those on the tablet, and the next backup follows.

To put a backed-up document back on the tablet, as a new copy beside the original:

```
rmhub restore "Uni/Notes"
```

## Ask the AI from the tablet

1. On the tablet, make a notebook called **AI Inbox** in the top folder and, if you like, a folder called **AI Outbox**.
2. Write one request per page, e.g. "Make 15 flashcards on orbital manoeuvres" or "One-page summary of photosynthesis with five questions". A page of plain notes comes back typed, with action items.
3. Plug the tablet in and run:

```
rmhub inbox
```

Answers appear in AI Outbox (or the top folder). A copy stays in `~/.rmhub/answers`. Each page is answered once, and again only if you change it. Only the pages of AI Inbox are sent to the AI, never the rest of your notes.

From the PC, without writing anything on the tablet:

```
rmhub make "a one-page cheat sheet on Hohmann transfers"
rmhub send notes.md photo.jpg paper.pdf report.docx
```

Word files become PDFs through Word itself, or LibreOffice, so pictures, tables and equations stay. Without either, only the text is sent, and rmhub says what it left out.

### Editable notebooks

Add `--notebook` to get a notebook with typed text you can edit on the tablet, instead of a PDF:

```
rmhub send report.docx notes.md --notebook
rmhub make "a packing list for a field trip" --notebook
rmhub inbox --notebook
```

Headings, bullets and checkboxes carry over. Tables become lists, and pictures in Word files are left out.

## Year planner

```
rmhub planner 2027 --upload
```

One PDF with a page for the year, each month, each week and each day. Tap a date, week number or arrow to move around.

## Options

| Variable | Default | Purpose |
| --- | --- | --- |
| `RMHUB_PROVIDER` | `claude` | `claude`, `grok` or `openai-compatible` |
| `RMHUB_CLAUDE_MODEL` | `claude-sonnet-5-5` | Claude model |
| `RMHUB_GROK_MODEL` | `grok-4.5` | Grok model |
| `RMHUB_HOME` | `~/.rmhub` | Where decks and reviews live |
| `RMHUB_BACKUP_DIR` | `~/.rmhub/backup` | Where tablet backups go |
| `RMHUB_TABLET_URL` | `http://10.11.99.1` | USB web interface address |
| `RMHUB_FONT`, `RMHUB_FONT_BOLD` | DejaVu Sans (included) | Your own TrueType fonts |

## Tests

```
pip install .[test] && pytest -q
```

They use a simulated tablet and a stand-in AI, so they need neither.

## Licence

Copyright (C) 2026 theonlyallana. rmhub is free software under the [GNU Affero General Public License](LICENSE), version 3 or later. It uses [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html), which is licensed under the AGPL or commercially. The DejaVu fonts in `rmhub/fonts` have [their own licence](rmhub/fonts/LICENSE-DejaVu.txt).

Built with help from Claude.
