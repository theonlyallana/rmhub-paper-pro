"""Command line for rmhub.

  rmhub new NAME --topic "..." | --text notes.txt [--provider claude|grok|openai-compatible] [-n 20]
  rmhub cards "Note" [-n 10] [--pages 1-4] [--upload]   (cards from your own handwritten note; run again to add more)
  rmhub import-csv NAME cards.csv      rmhub export-csv NAME
  rmhub list                           rmhub status NAME
  rmhub review NAME [--limit 30] [--upload]
  rmhub grade NAME --pdf annotated.pdf
  rmhub sync NAME [--ai]               (read marks from the tablet, grade, send next review; --ai also marks written answers)
  rmhub practice "Topic or note" [-n 4] [--level easy|medium|hard]   (problems to work out by hand)
  rmhub practice --mistakes            (fresh problems on what you got wrong before)
  rmhub mark                           (mark your working step by step, and log the mistakes)
  rmhub mistakes [NAME] [--upload]     (everything you still get wrong, or one deck's)
  rmhub backup [--dest DIR] [--if-connected | --on-connect] [--full]
  rmhub auto [on|off]                  (back up each time the tablet connects; alone, shows the last backup)
  rmhub restore "Folder/Name"          (put a backed-up document on the tablet as a new copy)
  rmhub restore-point [--out DIR]      (one checked file that can rebuild the whole tablet)
  Only with developer mode on:
  rmhub tablet-setup                   (let this PC in; asks for the tablet's password once)
  rmhub tablet-check                   (look at how it stores files; changes nothing)
  rmhub restore-all [FILE] [--only "Note"]   (after a wipe, put every note back in its folder)
  rmhub verify [FILE]                  (compare every note on the tablet with the restore point; changes nothing)
  rmhub tree                           rmhub mkdir "Folder/New"
  rmhub move "Note" "Folder/Other" --to "Folder"
  rmhub rename "Folder/Note" "New name"
  rmhub trash "Note"                   rmhub undo
  Without it:
  rmhub send FILE... [--notebook]      (PDF, EPUB, picture, Word, Markdown or text; --notebook makes it editable)
  rmhub inbox                          (answer the pages written in the AI Inbox notebook)
  rmhub planner 2027 [--upload]        (linked year, month, week and day pages)
  rmhub make "a cheat sheet on ..."    (the same, asked from the PC)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import ai, auto, explain, grading, inbox, learn, marks, notebook, pages, planner, practice, restorepoint, rmdoc, scheduler, tablet, word
from .backup import Backup, safe_name, walk
from .deck import Deck, DeckError, write_atomic
from .render import render_review
from .text import plain
from .usb import DEFAULT_URL, NotConnected, USBError, USBTablet


USES_TABLET = {"review", "sync", "mistakes", "backup", "restore", "send", "inbox", "planner", "make", "practice", "mark",
               "restore-point", "restore-all", "tree", "mkdir", "move", "rename", "trash", "undo", "tablet-check", "verify"}


def home() -> Path:
    return Path(os.environ.get("RMHUB_HOME", Path.home() / ".rmhub"))


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    if not s:
        raise SystemExit("deck name needs at least one letter or digit")
    return s


def deck_path(name: str) -> Path:
    return home() / "decks" / f"{slug(name)}.json"


def state_path(name: str) -> Path:
    return home() / "reviews" / slug(name) / "state.json"


def load_state(name: str) -> dict:
    p = state_path(name)
    return json.loads(p.read_text()) if p.exists() else {"pending": None, "graded": []}


def save_state(name: str, st: dict) -> None:
    write_atomic(state_path(name), json.dumps(st, indent=2))


def load_deck(name: str) -> Deck:
    p = deck_path(name)
    if not p.exists():
        raise SystemExit(f"no deck called {name!r}; run: rmhub list")
    return Deck.load(p)


def cmd_new(a) -> None:
    if deck_path(a.name).exists() and not a.force:
        raise SystemExit("deck exists; use --force to replace it")
    if a.text:
        material = Path(a.text).read_text(encoding="utf-8")
    elif a.topic:
        material = f"Topic: {a.topic}. Cover the core facts and ideas a learner should know."
    else:
        raise SystemExit("give --topic or --text")
    deck = ai.generate_deck(ai.get_provider(a.provider), a.name, material, a.n)
    deck.save(deck_path(a.name))
    print(f"Created {a.name!r}: {len(deck.cards)} cards from {a.provider}")


def cmd_cards(a) -> None:
    try:
        path, written = written_pages_of(a.note, a.dest, a.pages)
    except ValueError as e:
        raise SystemExit(f"error: {e}")
    name = a.deck or path.rpartition("/")[2]
    deck = Deck.load(deck_path(name)) if deck_path(name).exists() else Deck(name=name, source=f"notes:{path}")
    provider = ai.get_provider(a.provider)
    print(f"Asking {a.provider} to read {len(written)} pages of {path!r}...", flush=True)
    cards, check = learn.cards_from_notes(provider, path, written, a.n, [c.front for c in deck.cards])
    if cards:
        deck.cards += cards
        deck.save(deck_path(name))
    print(f"Added {len(cards)} cards to {name!r}, now {len(deck.cards)}")
    for c in cards:
        print(f"  {plain(c.front)}")
    if check:
        print("Worth checking in your notes:")
        for c in check:
            print(f"  {plain(c)}")
    if a.upload and cards:
        a.name, a.limit = name, 30
        with auto.tablet_lock(home() / "tablet.lock", wait=900):
            cmd_review(a)
    elif cards:
        print(f'Next: rmhub review "{name}" --upload')


def cmd_import_csv(a) -> None:
    deck = Deck.from_csv(a.name, Path(a.file).read_text(encoding="utf-8"))
    deck.save(deck_path(a.name))
    print(f"Imported {len(deck.cards)} cards into {a.name!r}")


def cmd_export_csv(a) -> None:
    sys.stdout.write(load_deck(a.name).to_csv())


def cmd_list(a) -> None:
    for p in sorted((home() / "decks").glob("*.json")):
        d = Deck.load(p)
        due = len(scheduler.due_cards(d, date.today()))
        print(f"{d.name}\t{len(d.cards)} cards\t{due} due today")


def cmd_status(a) -> None:
    d = load_deck(a.name)
    today = date.today()
    new = sum(1 for c in d.cards if not c.due)
    due = sum(1 for c in d.cards if c.due and scheduler.is_due(c, today))
    st = load_state(a.name)
    print(f"{d.name}: {len(d.cards)} cards, {due} due, {new} new")
    if st["pending"]:
        print(f"Pending review on tablet: {st['pending']['title']}")


def build_review(name: str, limit: int, today: date) -> dict:
    d = load_deck(name)
    cards = scheduler.due_cards(d, today, limit=limit)
    if not cards:
        raise SystemExit("nothing due today")
    title = f"{safe_name(d.name)} review {today.isoformat()} {datetime.now():%H%M}"
    out = home() / "reviews" / slug(name) / f"{title}.pdf"
    rv = render_review(d, cards, out, today=today, deck_path=str(deck_path(name)))
    pending = {"title": title, "pdf": str(rv.pdf), "manifest": str(rv.manifest), "review_id": rv.review_id}
    st = load_state(name)
    st["pending"] = pending
    save_state(name, st)
    print(f"Built {rv.pdf} ({len(cards)} cards)")
    return pending


def cmd_review(a) -> None:
    pending = build_review(a.name, a.limit, date.today())
    if a.upload:
        USBTablet(a.url).upload(Path(pending["pdf"]))
        print(f"Uploaded to tablet: '{pending['title']}'")


def waiting_reviews(name: str) -> list[Path]:
    """Manifests of the reviews that have not been graded, newest first."""
    done = set(load_state(name)["graded"])
    found = (home() / "reviews" / slug(name)).glob("*.manifest.json")
    return [p for p in sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
            if json.loads(p.read_text(encoding="utf-8"))["review_id"] not in done]


def mark_written(deck: Deck, reviews: list[tuple[Path, Path]], provider: ai.Provider) -> list[grading.Verdict]:
    """Have the AI mark the newest written answer to each card."""
    written: dict[str, bytes] = {}
    for pdf, manifest in reviews:
        written = grading.written_answers(pdf, manifest) | written
    if not written:
        print("No written answers to mark")
        return []
    print(f"Asking {provider.name} to mark {len(written)} written answers...", flush=True)
    try:
        return grading.mark(provider, [(deck.card(i), png) for i, png in written.items()])
    except ai.AIError as e:
        raise ai.AIError(f"{e}. Nothing was changed: sync again, or leave out --ai to use only your own marks") from e


def mistakes_path(name: str) -> Path:
    return home() / "mistakes" / f"{slug(name)}.json"


def apply_marks(name: str, reviews: list[tuple[Path, Path]], today: date, provider: ai.Provider | None = None) -> dict:
    """Grade the deck from (marked PDF, manifest) pairs, newest first. A card in several reviews takes its newest mark.

    With a provider, written answers are marked too. The owner's own mark still counts first.
    """
    st = load_state(name)
    ids = [json.loads(m.read_text(encoding="utf-8"))["review_id"] for _, m in reviews]
    for i in ids:
        if i in st["graded"]:
            raise SystemExit(f"review {i} was already graded")
    deck = load_deck(name)
    best: dict[str, marks.CardResult] = {}
    for pdf, manifest in reviews:
        for r in marks.read_grades(pdf, manifest):
            if r.card_id not in best or (best[r.card_id].status in ("unmarked", "missing") and r.status in ("graded", "ambiguous")):
                best[r.card_id] = r
    own = {i: r.grade for i, r in best.items() if r.status == "graded"}
    verdicts = mark_written(deck, reviews, provider) if provider else []
    by_ai = {v.card_id: v.grade for v in verdicts if v.grade and best[v.card_id].status == "unmarked"}
    counts = {"graded": 0, "graded by AI": 0, "unmarked": 0, "ambiguous": 0, "missing": 0}
    for r in best.values():
        if r.card_id in by_ai:
            counts["graded by AI"] += 1
            scheduler.apply_grade(deck.card(r.card_id), by_ai[r.card_id], today).history[-1]["by"] = "ai"
            continue
        counts[r.status] += 1
        if r.status == "graded":
            scheduler.apply_grade(deck.card(r.card_id), r.grade, today)
        else:
            where = f" (boxes are on page {r.page + 1})" if r.page is not None else ""
            print(f"  {r.status}, stays due{where}: {plain(deck.card(r.card_id).front)[:60]}")
    print(f"{len(best)} cards: " + ", ".join(f"{v} {k}" for k, v in counts.items() if v))
    counts["feedback"] = grading.feedback_page(verdicts, {c.id: c for c in deck.cards}, own) if verdicts else ""
    if not own and not by_ai:
        return counts  # nothing to record; the same reviews can still be marked
    deck.save(deck_path(name))
    if verdicts:
        grading.MistakeLog(mistakes_path(name)).add(verdicts, today)
    st["graded"] += ids
    if st["pending"] and st["pending"]["review_id"] in ids:
        st["pending"] = None
    save_state(name, st)
    return counts


def cmd_grade(a) -> None:
    st = load_state(a.name)
    manifest = Path(a.manifest) if a.manifest else (Path(st["pending"]["manifest"]) if st["pending"] else None)
    if not manifest:
        raise SystemExit("no pending review; pass --manifest")
    apply_marks(a.name, [(Path(a.pdf), manifest)], date.today())


def fetch_review(manifest: Path, tab: USBTablet) -> Path | None:
    """Download a marked review, making sure it is this one and not another with the same title."""
    title = manifest.name.removesuffix(".manifest.json")
    review_id = json.loads(manifest.read_text(encoding="utf-8"))["review_id"]
    dest = manifest.with_name(f"{title} - marked.pdf")
    for hit in tab.find(title):
        tab.download(hit["ID"], dest, "pdf")
        if marks.is_review(dest, review_id):
            return dest
    return None


def send_feedback(name: str, feedback: str, tab: USBTablet) -> None:
    now = datetime.now()
    title = f"{load_deck(name).name} feedback {now:%Y-%m-%d %H%M}"
    pdf = pages.write_pdf(title, feedback, home() / "answers" / f"{safe_name(title)}.pdf")
    tab.upload(pdf, inbox.outbox_id(tab))
    print(f"Sent '{pdf.stem}' to the tablet")


def cmd_sync(a) -> None:
    tab = USBTablet(a.url)
    pending = load_state(a.name)["pending"]
    today = date.today()
    waiting = waiting_reviews(a.name)
    found = [(pdf, m) for m in waiting if (pdf := fetch_review(m, tab))]
    if found:
        for _, m in found:
            print(f"Reading '{m.name.removesuffix('.manifest.json')}'")
        counts = apply_marks(a.name, found, today, ai.get_provider(a.provider) if a.ai else None)
        if not counts["graded"] and not counts["graded by AI"]:
            if counts["feedback"]:
                send_feedback(a.name, counts["feedback"], tab)
            print("No marks yet. Mark one of the four boxes at the bottom of each answer page, close the review, then sync again")
            return
        # a review left over from before these grades must not be graded later
        st = load_state(a.name)
        st["graded"] += [i for m in waiting if (i := json.loads(m.read_text(encoding="utf-8"))["review_id"]) not in st["graded"]]
        st["pending"] = None
        save_state(a.name, st)
        print("You can now delete the reviews read above from the tablet")
        if counts["feedback"]:
            send_feedback(a.name, counts["feedback"], tab)
    elif pending:
        raise SystemExit(f"'{pending['title']}' is not in the tablet's top folder, so its marks can't be read. "
                         f"Move it back there and sync again, or start over with: rmhub review \"{a.name}\" --upload")
    try:
        pending = build_review(a.name, a.limit, today)
    except SystemExit as e:
        print(e)
        return
    tab.upload(Path(pending["pdf"]))
    print(f"Uploaded next review to tablet: '{pending['title']}'")


def practice_dir() -> Path:
    return home() / "practice"


def practice_log() -> practice.Log:
    return practice.Log(home() / "mistakes" / "practice" / "log.json")


def written_pages_of(note: str, dest: str | None, which: str | None) -> tuple[str, list[pages.PageImage]]:
    """A note's path in the backup and its pages with writing."""
    b = Backup(backup_dir(dest))
    path = learn.find_note(b.index, note)
    first, last = (int(x) for x in (which.split("-") * 2)[:2]) if which else (1, 10**6)
    written = [p for p in pages.written_pages(b.library / f"{path}.pdf") if first <= p.number <= last]
    if not written:
        raise ValueError(f"no writing found in {path!r}" + (f" on pages {which}" if which else ""))
    if len(written) > learn.MAX_PAGES:
        raise ValueError(f"{path!r} has {len(written)} written pages; do at most {learn.MAX_PAGES} at a time, "
                         f"e.g. --pages {written[0].number}-{written[learn.MAX_PAGES - 1].number}")
    return path, written


def cmd_explain(a) -> None:
    b, tab, folder = Backup(backup_dir(a.dest)), None, None
    if not a.no_upload:
        tab = USBTablet(a.url)
        print("Getting the latest copy of your notes...", flush=True)
        try:
            with auto.tablet_lock(home() / "tablet.lock", wait=900):
                failed = b.run(tab).failed
        except NotConnected:
            tab, failed = None, {}
            print("Tablet not connected, so this uses your last backup")
    try:
        path, written = written_pages_of(a.note, a.dest, a.pages)
    except ValueError as e:
        raise SystemExit(f"error: {e}")
    where, _, name = path.rpartition("/")
    if tab:
        doc_id = next(i for i, e in b.index.items() if e["path"] == path and not e.get("deleted"))
        folder = next((f for f in b.folders if folder_path(b.folders, f) == where), None)
        if any(label.rpartition("/")[2] == name for label in failed):
            print(f"The latest copy of {name!r} could not be read, so this uses the one saved {b.index[doc_id]['saved']}")
    provider = ai.get_provider(a.provider)
    print(f"Asking {a.provider} to read {len(written)} pages of {path!r}. This can take a few minutes...", flush=True)
    ex = explain.write(provider, f"{name}, explained", written)
    if drawn := len(ex.figures()):
        print(f"Checking {drawn} pictures and equations...", flush=True)
        explain.check_figures(provider, ex)
    n, base = 2, home() / "explainers" / f"{safe_name(name)} - explained.pdf"
    out = base
    while out.exists():
        out, n = base.with_name(f"{base.stem} {n}.pdf"), n + 1
    explain.render(ex, out)
    for why in ex.dropped:
        print(f"  Left out: {plain(why)}")
    for c in ex.check:
        print(f"  Check in your note: {plain(c)}")
    print(f"Saved {out}")
    if tab:
        with auto.tablet_lock(home() / "tablet.lock", wait=900):
            tab.upload(out, folder)
        print(f"Sent {out.stem!r} to the tablet, " + (f"in {where}" if folder else "in the top folder"))


def folder_path(folders: dict, folder_id: str) -> str:
    """A tablet folder's path as the backup names it."""
    parts = []
    while folder_id in folders and len(parts) < 50:
        parts.insert(0, safe_name(folders[folder_id]["name"]))
        folder_id = folders[folder_id]["parent"]
    return "/".join(parts)


def cmd_practice(a) -> None:
    old, notes, topic = practice_log().open(), [], a.topic
    if a.mistakes:
        if topic:
            raise SystemExit("give a topic or --mistakes, not both")
        if not old:
            print("No open mistakes from practice")
            return
        topic, a.n = "the old mistakes listed below, one problem for each", min(a.n, len(old))
        old = sorted(old, key=lambda e: e["date"])[:a.n]
    elif not topic:
        raise SystemExit('say what to practise, e.g. rmhub practice "quadratic equations", or use --mistakes')
    elif not a.no_note:
        try:
            path, notes = written_pages_of(topic, a.dest, a.pages)
            topic = path.rpartition("/")[2]
            print(f"Using {len(notes)} pages of your note {path!r} (--no-note leaves it out)")
        except learn.NoSuchNote:
            pass
        except ValueError as e:
            raise SystemExit(f"error: {e}")
    provider = ai.get_provider(a.provider)
    print(f"Asking {a.provider} for {a.n} problems...", flush=True)
    earlier = [p.question for s in practice.sheets(practice_dir()) if a.mistakes or s.topic == topic for p in s.problems]
    title, problems = practice.write_problems(provider, topic, a.n, a.level, notes, old, earlier)
    now = datetime.now()
    sheet = practice.Sheet(f"{now:%Y%m%d-%H%M%S}", f"Practice {safe_name(title)} {now:%Y-%m-%d %H%M}",
                           "Mistakes" if a.mistakes else topic, problems)
    pdf = practice.render(sheet, practice_dir() / f"{sheet.title}.pdf")
    if not a.no_upload:
        USBTablet(a.url).upload(pdf)
    sheet.save(practice_dir())
    retries = sum(p.retries is not None for p in problems)
    print(f"{'Saved' if a.no_upload else 'Sent to the tablet:'} {sheet.title!r}, {len(problems)} problems"
          + (f", {retries} on earlier mistakes" if retries else ""))
    print("Work them out on the tablet, close the sheet, then run: rmhub mark")


def cmd_mark(a) -> None:
    waiting = [s for s in practice.sheets(practice_dir()) if s.waiting]
    if not waiting:
        print("No practice waiting to be marked")
        return
    tab = USBTablet(a.url)
    on_tablet = {item.get("VissibleName"): item["ID"] for item, _ in walk(tab)}  # in any folder
    provider, today, seen = None, date.today(), 0
    for sheet in waiting:
        if sheet.title not in on_tablet:
            continue
        with tempfile.TemporaryDirectory() as d:
            marked = tab.download_pdf(on_tablet[sheet.title], Path(d) / "sheet.pdf")
            work = practice.working(marked, practice_dir() / f"{sheet.title}.pdf", sheet)
        work = {k: v for k, v in work.items() if k in sheet.waiting}
        if not work:
            print(f"{sheet.title!r}: nothing new written yet")
            continue
        seen += 1
        provider = provider or ai.get_provider(a.provider)
        print(f"{sheet.title!r}: asking {a.provider} to mark {len(work)} problems...", flush=True)
        results = practice.mark(provider, sheet, work)
        title = f"{sheet.title} marked {datetime.now():%H%M%S}"
        pdf = pages.write_pdf(title, practice.feedback(sheet, results), home() / "answers" / f"{title}.pdf")
        log = practice_log()
        for k, r in results.items():
            p = sheet.problems[k]
            if r["verdict"] == "unreadable":
                print(f"  {k + 1}. could not be read; write it more clearly and run this again")
                continue
            p.verdict = r["verdict"]
            log.record(sheet.topic, p, r, today)
            print(f"  {k + 1}. {practice.VERDICTS[p.verdict]}" + (f": {r['first_error']}" if r["first_error"] else ""))
        log.save()
        sheet.save(practice_dir())
        tab.upload(pdf, inbox.outbox_id(tab))
        left = len(sheet.waiting)
        print(f"  Sent {title!r}" + (f"; {left} problems still to do" if left else ""))
    if not seen:
        print("Write on a practice sheet, close it, then run this again")
        return
    if n := len(practice_log().open()):
        print(f"Open mistakes: {n}. For fresh problems on them: rmhub practice --mistakes")


def all_mistakes() -> str:
    """One page of everything still open, from practice and from every deck."""
    out = [practice_log().page()]
    for f in sorted((home() / "mistakes").glob("*.json")):
        if (home() / "decks" / f.name).exists():
            deck = Deck.load(home() / "decks" / f.name)
            if page := grading.MistakeLog(f).page({c.id: c for c in deck.cards}):
                out.append(f"## Flashcards: {deck.name}\n\n{page}")
    return "\n\n".join(filter(None, out))


def cmd_mistakes(a) -> None:
    if not a.name:
        page = all_mistakes()
        if not page:
            print("No open mistakes")
            return
        title = f"Mistake log {date.today().isoformat()}"
        pdf = pages.write_pdf(title, page, home() / "answers" / f"{title}.pdf")
        print(f"Saved {pdf}")
        if a.upload:
            USBTablet(a.url).upload(pdf)
            print("Sent to the tablet")
        return
    deck = load_deck(a.name)
    log = grading.MistakeLog(mistakes_path(a.name))
    page = log.page({c.id: c for c in deck.cards})
    if not page:
        print("No open mistakes")
        return
    title = f"{deck.name} mistakes {date.today().isoformat()}"
    pdf = pages.write_pdf(title, page, home() / "answers" / f"{safe_name(title)}.pdf")
    print(f"Cards to go over: {len(log.open_mistakes())}, in {pdf}")
    if a.upload:
        USBTablet(a.url).upload(pdf)
        print("Sent to the tablet")


def backup_dir(given: str | None) -> Path:
    return Path(given or os.environ.get("RMHUB_BACKUP_DIR") or home() / "backup")


def history() -> auto.History:
    return auto.History(home() / "backup-history.json")


def cmd_backup(a) -> None:
    dest = backup_dir(a.dest)
    try:
        rep = Backup(dest).run(
            USBTablet(a.url), full=a.full, progress=lambda n, total, label: print(f"[{n}/{total}] {label}", flush=True))
    except NotConnected:
        if a.if_connected:
            history().record()
            print("Tablet not connected; nothing to do")
            return
        raise
    except Exception as e:  # a scheduled run has no window to show it in
        history().record(error=str(e) or type(e).__name__)
        raise
    history().record(rep)
    for label, items in (("new", rep.new), ("updated", rep.updated), ("deleted on tablet, copy kept", rep.deleted)):
        for x in items:
            print(f"  {label}: {x}")
    for x, why in rep.failed.items():
        print(f"  FAILED: {x} ({why})")
    print(f"Backup in {dest}: {len(rep.new)} new, {len(rep.updated)} updated, "
          f"{rep.unchanged} unchanged, {len(rep.failed)} failed")
    print(f"Browse your notes: {dest / 'Library.html'}")
    if rep.failed:
        raise SystemExit(1)


def backup_on_connect(a) -> None:
    def backup() -> bool:
        try:
            with auto.tablet_lock(home() / "tablet.lock", wait=0):
                cmd_backup(a)
        except (NotConnected, auto.Busy):
            return False
        except USBError:  # it went to sleep halfway; what was copied is kept, so the next try is shorter
            return False
        except SystemExit:  # some notes could not be saved: because of the notes, or because the tablet went to sleep?
            try:
                USBTablet(a.url).list()
            except USBError:
                return False
        return True

    auto.on_connect(urlsplit(a.url).hostname, backup, lambda: history().record(
        error=f"the tablet was plugged in but did not answer for {auto.ANSWER_WAIT // 60} minutes. Wake it, check that "
              "Settings > Storage > USB web interface is on, then unplug it and plug it in again"))


def cmd_auto(a) -> None:
    if a.state == "on":
        auto.turn_on(a.dest)
        print("Automatic backup is on. It runs each time the tablet connects, while you are signed in to Windows.")
    elif a.state == "off":
        auto.turn_off()
        print("Automatic backup is off")
    else:
        print({"connection": "Automatic backup is on. It runs each time the tablet connects.",
               "timer": "Automatic backup is on, but still with the old timer, every 10 minutes. To back up when the tablet connects, run: rmhub auto on",
               }.get(auto.kind(), "Automatic backup is off"))
        print("\n".join(history().lines()))


def cmd_restore(a) -> None:
    lib = Backup(backup_dir(a.dest)).library
    src = Path(a.document) if a.document.lower().endswith(".rmdoc") else lib / f"{a.document}.rmdoc"
    if not src.exists():
        raise SystemExit(f"no backup of {a.document!r}; look in {lib}")
    name = f"{src.stem} (restored)"
    with tempfile.TemporaryDirectory() as d:
        try:
            copy = rmdoc.make_copy(src, Path(d) / f"{safe_name(name)}.rmdoc", name)
        except (ValueError, OSError) as e:
            raise SystemExit(f"error: {e}")
        USBTablet(a.url).upload(copy)
    print(f"Sent {name!r} to the tablet's top folder; the original there is untouched")


def cmd_restore_point(a) -> None:
    b = Backup(backup_dir(a.dest))
    rep = b.run(USBTablet(a.url), full=True, progress=lambda n, total, label: print(f"[{n}/{total}] {label}", flush=True))
    history().record(rep)
    if rep.failed:
        raise SystemExit("error: no restore point made; not saved: " + ", ".join(rep.failed))
    now = datetime.now()
    out = Path(a.out or home() / "restore-points") / f"reMarkable {now:%Y-%m-%d %H%M}.zip"
    info = restorepoint.create(b, out, now)
    docs = info["documents"].values()
    print(f"Checked {len(docs)} notes, {sum(d['pages'] for d in docs)} pages and {len(info['folders'])} folders")
    print(f"Restore point: {out}")
    print("Copy it to another drive too. It does not hold tablet settings, custom templates or the trash.")


def ssh() -> tablet.SSH:
    return tablet.SSH(home() / "ssh")


def open_tablet() -> tablet.Tablet:
    return tablet.Tablet(ssh())


def cmd_tablet_setup(a) -> None:
    print("Type the tablet's password when asked. It is on the tablet under Settings > General > Help > About > "
          "Copyrights and licenses.")
    ssh().setup()
    print("This PC can now manage the tablet's folders")


def cmd_tablet_check(a) -> None:
    print(open_tablet().check())


def restore_point_file(given: str | None) -> Path:
    file = Path(given) if given else max((home() / "restore-points").glob("*.zip"), key=lambda p: p.stat().st_mtime, default=None)
    if not file:
        raise SystemExit("no restore point found; give its file name")
    print(f"From {file}")
    return file


def cmd_verify(a) -> None:
    r = restorepoint.verify(restore_point_file(a.file), open_tablet())
    print(f"{len(r['same'])} notes are identical to the restore point")
    for key, label in (("edited", "changed on the tablet since then"), ("damaged", "DAMAGED"), ("missing", "MISSING"), ("folders", "FOLDER MISSING")):
        for x in r[key]:
            print(f"  {label}: {x}")
    if r["damaged"] or r["missing"] or r["folders"]:
        raise SystemExit("Some notes are not complete on the tablet. The restore point still has them")
    print("Nothing is missing or damaged")


def cmd_restore_all(a) -> None:
    file = restore_point_file(a.file)
    r = restorepoint.restore(file, open_tablet(), only=a.only,
                             progress=lambda n, total, label: print(f"[{n}/{total}] {label}", flush=True))
    print(f"Put back {r['documents']} notes and {r['folders']} folders; {r['already there']} notes were already there")
    if r["older"]:
        print("STOP: the tablet holds an older copy of these, which was left alone: " + ", ".join(r["older"]))


def cmd_tree(a) -> None:
    t = open_tablet().read()
    for i, _, depth in t.walk():
        print("  " * depth + t.name(i) + ("/" if t.is_folder(i) else ""))


def cmd_organise(a) -> None:
    def edit(t: tablet.Tree) -> None:
        if a.cmd == "mkdir":
            t.folder(a.folder)
        elif a.cmd == "move":
            ids = [t.find(x) for x in a.items]
            to = t.folder(a.to)
            for i in ids:
                t.move(i, to)
        elif a.cmd == "rename":
            t.rename(t.find(a.item), a.name)
        else:
            for i in [t.find(x) for x in a.items]:
                t.move(i, tablet.TRASH)
    record = home() / "tablet-changes" / f"{datetime.now():%Y%m%d-%H%M%S-%f}.json"
    open_tablet().change(edit, record)
    print("Done; to reverse it: rmhub undo" if record.exists() else "Nothing to change")


def cmd_undo(a) -> None:
    records = sorted((home() / "tablet-changes").glob("*.json"))
    if not records:
        raise SystemExit("nothing to undo")
    record = json.loads(records[-1].read_text(encoding="utf-8"))
    open_tablet().change(lambda t: tablet.undo(t, record))
    records[-1].rename(records[-1].with_suffix(".undone"))
    print("Undone")


def cmd_send(a) -> None:
    tab = USBTablet(a.url)
    for f in map(Path, a.files):
        if not f.is_file():
            raise SystemExit(f"no such file: {f}")
        with tempfile.TemporaryDirectory() as d:
            out, kind = Path(d) / f"{f.stem}.pdf", f.suffix.lower()
            if kind in (".png", ".jpg", ".jpeg"):
                f = pages.image_to_pdf(f, out)
            elif kind == ".docx" and not a.notebook and word.to_pdf(f, out):
                f = out
            elif kind in (".md", ".txt", ".docx"):
                try:
                    text = word.read_docx(f) if kind == ".docx" else f.read_text(encoding="utf-8-sig")
                    if kind == ".docx" and (lost := word.left_out(f)):
                        print(f"  Left out of {f.name}: {', '.join(lost)}. "
                              + ("A notebook holds only text; send it without --notebook to keep them" if a.notebook else
                                 "Word could not make the PDF; in Word, save it as PDF and send that"))
                except ValueError as e:
                    raise SystemExit(f"error: {e}")
                f = (notebook.write_notebook(f.stem, text, out.with_suffix(".rmdoc")) if a.notebook
                     else pages.write_pdf(f.stem, text, out))
            elif a.notebook:
                raise SystemExit(f"--notebook works with Word, Markdown and text files, not {f.name}")
            tab.upload(f)
        print(f"Sent {f.stem!r} to the tablet")


def deliver(answer: inbox.Answer, tab: USBTablet | None, editable: bool = False) -> str:
    """Save an answer on this PC and, if tab is given, put it on the tablet. Returns where it went."""
    if answer.body:
        saved = inbox.save(answer, home() / "answers", datetime.now(), editable)
        if tab:
            tab.upload(saved, inbox.outbox_id(tab))
    if answer.deck:
        name, n = answer.deck.name, 2
        while deck_path(answer.deck.name).exists():  # never replace a deck that has review history
            answer.deck.name, n = f"{name} {n}", n + 1
        answer.deck.save(deck_path(answer.deck.name))
        pending = build_review(answer.deck.name, 30, date.today())
        if tab:
            tab.upload(Path(pending["pdf"]))  # top folder, where sync looks for it
        return f"flashcard deck {answer.deck.name!r} ({len(answer.deck.cards)} cards)"
    return f"{answer.title!r}" + ("" if tab else f" saved as {saved}")


def cmd_inbox(a) -> None:
    tab = USBTablet(a.url)
    state = inbox.State(home() / "inbox.json")
    todo = inbox.new_pages(tab, state, home() / "inbox")
    if not todo:
        print("Nothing new in the AI Inbox")
        return
    provider, failed = ai.get_provider(a.provider), 0
    if len(todo) > a.limit:
        print(f"{len(todo)} new pages; doing the first {a.limit} (use --limit for more)")
    for key, page in todo[:a.limit]:
        print(f"Page {page.number}: asking {a.provider}...", flush=True)
        try:
            answer = inbox.ask(provider, "Answer the attached page.", page.tiles)
            where = deliver(answer, tab, a.notebook)
        except (ai.AIError, USBError, tablet.TabletError) as e:
            failed += 1
            print(f"  FAILED: {e}")
            continue
        state.add(key, {"title": answer.title, "request": answer.request, "when": datetime.now().isoformat(timespec="seconds")})
        print(f"  Read as: {answer.request}\n  Sent {where}")
    if failed:
        raise SystemExit(1)


def cmd_make(a) -> None:
    answer = inbox.ask(ai.get_provider(a.provider), a.request)
    where = deliver(answer, None if a.no_upload else USBTablet(a.url), a.notebook)
    print(f"Made {where}")


def cmd_planner(a) -> None:
    pdf = planner.write_planner(a.year, home() / f"Planner {a.year}.pdf")
    print(f"Made {pdf}")
    if a.upload:
        USBTablet(a.url).upload(pdf)
        print("Sent to the tablet")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="rmhub", description="Free AI flashcards and backup for reMarkable Paper Pro")
    p.add_argument("--url", default=os.environ.get("RMHUB_TABLET_URL", DEFAULT_URL), help="USB web interface URL")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("new", help="generate a deck with AI")
    s.add_argument("name"); s.add_argument("--topic"); s.add_argument("--text")
    s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude"))
    s.add_argument("-n", type=int, default=20); s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_new)

    s = sub.add_parser("cards", help="flashcards from one of your own handwritten notes")
    s.add_argument("note", help='name or path in the backup, e.g. "Wave Motion"')
    s.add_argument("-n", type=int, default=10, help="most cards to add"); s.add_argument("--pages", help="e.g. 3 or 1-4")
    s.add_argument("--deck", help="deck to add to (default: the note's name)"); s.add_argument("--dest", help="backup folder, if not the default")
    s.add_argument("--upload", action="store_true", help="send the review to the tablet too")
    s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude")); s.set_defaults(fn=cmd_cards)
    s = sub.add_parser("explain", help="a short explainer, with diagrams, for one of your own handwritten notes")
    s.add_argument("note", help='name or path of the note, e.g. "Wave Motion"'); s.add_argument("--pages", help="e.g. 3 or 1-4")
    s.add_argument("--no-upload", action="store_true", help="use the last backup and only save the PDF on this PC")
    s.add_argument("--dest", help="backup folder, if not the default")
    s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude")); s.set_defaults(fn=cmd_explain)
    s = sub.add_parser("import-csv"); s.add_argument("name"); s.add_argument("file"); s.set_defaults(fn=cmd_import_csv)
    s = sub.add_parser("export-csv"); s.add_argument("name"); s.set_defaults(fn=cmd_export_csv)
    s = sub.add_parser("list"); s.set_defaults(fn=cmd_list)
    s = sub.add_parser("status"); s.add_argument("name"); s.set_defaults(fn=cmd_status)
    s = sub.add_parser("review", help="build today's review PDF")
    s.add_argument("name"); s.add_argument("--limit", type=int, default=30); s.add_argument("--upload", action="store_true")
    s.set_defaults(fn=cmd_review)
    s = sub.add_parser("grade", help="read marks from an annotated PDF")
    s.add_argument("name"); s.add_argument("--pdf", required=True); s.add_argument("--manifest")
    s.set_defaults(fn=cmd_grade)
    s = sub.add_parser("sync", help="download marks, grade, upload next review")
    s.add_argument("name"); s.add_argument("--limit", type=int, default=30)
    s.add_argument("--ai", action="store_true", help="have the AI mark your written answers and send feedback")
    s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude")); s.set_defaults(fn=cmd_sync)
    s = sub.add_parser("mistakes", help="a page of the cards you last got wrong in writing")
    s.add_argument("name", nargs="?", help="one deck (default: everything, practice included)")
    s.add_argument("--upload", action="store_true"); s.set_defaults(fn=cmd_mistakes)
    s = sub.add_parser("practice", help="problems to work out by hand on the tablet")
    s.add_argument("topic", nargs="?", help='a topic, or the name of one of your notes, e.g. "Wave Motion"')
    s.add_argument("-n", type=int, default=4, choices=range(1, 11), metavar="1-10"); s.add_argument("--level", choices=practice.LEVELS, default="medium")
    s.add_argument("--mistakes", action="store_true", help="only what you got wrong before")
    s.add_argument("--no-note", action="store_true", help="don't send a note of the same name to the AI")
    s.add_argument("--pages", help="pages of the note, e.g. 1-4"); s.add_argument("--dest", help="backup folder, if not the default")
    s.add_argument("--no-upload", action="store_true"); s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude"))
    s.set_defaults(fn=cmd_practice)
    s = sub.add_parser("mark", help="mark the practice you worked out on the tablet")
    s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude")); s.set_defaults(fn=cmd_mark)

    s = sub.add_parser("backup", help="copy every document on the tablet to this PC")
    s.add_argument("--dest", help="backup folder (default: RMHUB_BACKUP_DIR, else ~/.rmhub/backup)")
    s.add_argument("--if-connected", action="store_true", help="do nothing if the tablet is unplugged (for schedules)")
    s.add_argument("--on-connect", action="store_true", help="wait for the tablet, back up once, then wait until it is unplugged (used by rmhub auto)")
    s.add_argument("--full", action="store_true", help="download everything again, not only what changed")
    s.set_defaults(fn=cmd_backup)

    s = sub.add_parser("restore", help="put a backed-up document on the tablet as a new copy")
    s.add_argument("document", help='name in the backup, e.g. "Uni/Notes", or a .rmdoc file')
    s.add_argument("--dest", help="backup folder, if not the default"); s.set_defaults(fn=cmd_restore)
    s = sub.add_parser("send", help="send files to the tablet")
    s.add_argument("files", nargs="+")
    s.add_argument("--notebook", action="store_true", help="Word, Markdown and text become an editable notebook"); s.set_defaults(fn=cmd_send)
    s = sub.add_parser("inbox", help="answer the pages written in the AI Inbox notebook")
    s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude"))
    s.add_argument("--notebook", action="store_true", help="answer as an editable notebook instead of a PDF")
    s.add_argument("--limit", type=int, default=10, help="most pages to send to the AI in one run"); s.set_defaults(fn=cmd_inbox)
    s = sub.add_parser("planner", help="a linked planner for a year")
    s.add_argument("year", type=int, choices=range(2000, 2100), metavar="YEAR")
    s.add_argument("--upload", action="store_true"); s.set_defaults(fn=cmd_planner)
    s = sub.add_parser("make", help="ask for a page from the PC")
    s.add_argument("request"); s.add_argument("--provider", default=os.environ.get("RMHUB_PROVIDER", "claude"))
    s.add_argument("--notebook", action="store_true", help="answer as an editable notebook instead of a PDF")
    s.add_argument("--no-upload", action="store_true", help="only save the PDF on this PC"); s.set_defaults(fn=cmd_make)

    s = sub.add_parser("auto", help="back up by itself each time the tablet connects (Windows)")
    s.add_argument("state", nargs="?", choices=("on", "off")); s.add_argument("--dest", help="backup folder, if not the default")
    s.set_defaults(fn=cmd_auto)

    s = sub.add_parser("restore-point", help="one checked file that can rebuild the whole tablet")
    s.add_argument("--dest", help="backup folder, if not the default")
    s.add_argument("--out", help="where to write it (default: ~/.rmhub/restore-points)"); s.set_defaults(fn=cmd_restore_point)
    s = sub.add_parser("tablet-setup", help="developer mode: let this PC in"); s.set_defaults(fn=cmd_tablet_setup)
    s = sub.add_parser("restore-all", help="developer mode: put every note back after a wipe")
    s.add_argument("file", nargs="?", help="default: the newest restore point")
    s.add_argument("--only", metavar="NOTE", help='one note, e.g. "Uni/Optics"'); s.set_defaults(fn=cmd_restore_all)
    s = sub.add_parser("verify", help="developer mode: compare every note on the tablet with a restore point; changes nothing")
    s.add_argument("file", nargs="?", help="default: the newest restore point"); s.set_defaults(fn=cmd_verify)
    s = sub.add_parser("tablet-check", help="developer mode: check the tablet stores its files as rmhub expects")
    s.set_defaults(fn=cmd_tablet_check)
    s = sub.add_parser("tree", help="developer mode: show the tablet's folders"); s.set_defaults(fn=cmd_tree)
    s = sub.add_parser("mkdir", help="developer mode: make a folder"); s.add_argument("folder"); s.set_defaults(fn=cmd_organise)
    s = sub.add_parser("move", help="developer mode: move notes or folders")
    s.add_argument("items", nargs="+"); s.add_argument("--to", required=True, help='folder, made if missing; "/" is the top')
    s.set_defaults(fn=cmd_organise)
    s = sub.add_parser("rename", help="developer mode: rename a note or folder")
    s.add_argument("item"); s.add_argument("name"); s.set_defaults(fn=cmd_organise)
    s = sub.add_parser("trash", help="developer mode: move to the tablet's trash")
    s.add_argument("items", nargs="+"); s.set_defaults(fn=cmd_organise)
    s = sub.add_parser("undo", help="developer mode: reverse the last folder change"); s.set_defaults(fn=cmd_undo)

    a = p.parse_args(argv)
    try:
        if a.cmd not in USES_TABLET:
            try:
                a.fn(a)
            except auto.Busy as e:
                raise SystemExit(f"error: {e}")
            return
        if getattr(a, "on_connect", False):
            backup_on_connect(a)
            return
        scheduled = getattr(a, "if_connected", False)
        try:
            with auto.tablet_lock(home() / "tablet.lock", wait=0 if scheduled else 900):
                a.fn(a)
        except auto.Busy as e:
            if not scheduled:
                raise SystemExit(f"error: {e}")
    except (DeckError, ai.AIError, USBError, tablet.TabletError) as e:
        raise SystemExit(f"error: {e}")


if __name__ == "__main__":
    main()
