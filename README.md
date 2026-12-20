# Tome Raider

A proof of concept that spots the books worth pulling in bookshelf photos.

A small web app that follows automation plan v4. You upload shelf photos and pick the shelf category, and it returns the books worth pulling. Each pull comes with a numbered box on the photo, a crop of its spine, where to find it, why it's flagged, what to check in hand, matching sales from the price file, and Terapeak, eBay and AbeBooks lookup links.

## How it works
A **Capture** keeps the shelf photos and their settings. Each **Run** reads one Capture and records the flowchart
**Version** it used. Repeated uploads with identical photos and settings reuse a finished Run on that Version.
The Run button starts a fresh read.

The worker copies a capture's photos into a temporary folder on the app's disk, runs the steps below there, then saves the run's results and images to the store and deletes the folder.

1. **Shelf finding:** one Sonnet 5.5 call on a 1568 px overview of the photo returns the shelf bands.
2. **Reading:** each shelf is cut into overlapping full-resolution crops, with red lines marking the part each crop owns and a percentage ruler along the top. Sonnet lists every spine in TSV: position, literal text, author, title, imprint, format, jacket, look, appearance and marks. Books listed by two neighbouring crops are removed in code.
3. **Close-ups:** up to three sheets per photo of the spines read least well, each enlarged about three times, are read again (about 2–3¢). This is how the faint *Odyssey* on the fine-bindings shelf gets read.
4. **Second read (optional):** on rare, extremely rare and signed shelves, Opus 5.5 looks only for flat, stacked and hidden books. Only books the first read missed are added. Books listed twice (boxes on top of each other with similar titles, as happens with flat books and at the photo's edge) are dropped, before and after the close-ups.
5. **Rules:** `shelfscan/rules.py` applies plan v4 as fixed code, with tuning from testing:
   - a year printed on the spine (1935 or MCMXXXV) overrides the model's guess at the book's age;
   - retold and abridged editions don't borrow the original's sales;
   - a modern copy on a thrift or cheap shelf needs at least two matching sales;
   - an old copy that finds no sales by its author or full title may match on two distinctive title words ("Arabian Nights", "The Secret Garden"), using only listings not dated 1970 or later, because editors and translators get read as authors and old spines often name no author;
   - **a book with no author on the spine** (the SME's note of 29 October 2026, settled 8 November) is found by its whole title alone when it has two distinctive words or more, the title stands alone in the listings ("The Red Barn" isn't "The Red Barn Mystery"), they agree on another word, it isn't a common phrase (more than 20 listings), and a publisher the spine shows clearly is in them. If its title still finds nothing, `shelfscan/catalogs.py` looks it up in **Open Library**, then the **Internet Archive** (free, about a second a book), before the rules run: a record counts when it has the same title, a person as author, the spine's publisher if it shows one and the record names any, and a year that fits the spine's look; most of the records must agree. The author found is used like one read on the spine, the card says where it came from, and it's kept with the reading so replays don't ask again. Sales found with it count only where the title stands alone in the listing. Chosen over the Library of Congress (about 7 seconds a title), Wikidata (almost no books) and a web search (about a cent a book): on 145 hand-checked authorless books from the shop's photos, it named the right author for 47 and a wrong one for 4. `tests/catalogs_check.py` checks it offline;
   - on rare and extremely rare shelves, antique books, and old ones whose spine shows illustrations, a translation or a small press, are listed as **lesser-known leads** (blue) when the price file has nothing on them;
   - several copies of one title share a single entry and number, the most promising copy first;
   - **story collections, anthologies and omnibuses** are treated like paperbacks: left out unless their title is on the keep list (the SME's rule, since most sell for little). A book is recognised by its title ("stories", "novels", "anthology"...), by the form the notes give it (they have the last word), or, if the notes give none, by the list of collections found in the price file. Illustrated and fine-press editions are kept anyway. The read-only **Collections** page shows the pinned catalogue and the keep list from the Version's `data/rules.json`. `tools/classify_collections.py` rebuilds the catalogue from sales files;
   - **extremely rare and signed shelves** are priced high already, so they have no minimum value, and age alone (an antique look) doesn't list a book there. Every book with a sign of value is listed in one **check order**, likeliest value first, with a short table at the top of the photo giving each book's place, likely value and the first thing to check. The likely value comes from the best evidence there is: sales of this title, then, for a title with none, the lower quartile of the author's signed sales (for a signed copy) or of the author's other sales (rough guides; an author with three or more sales also counts as a sign of value on these shelves). Books with no price evidence come last, strongest signs first. On these shelves the reading prompt also asks for **signed stickers** on spines and jackets.
   - **Signed copies** (the SME's rules of 8 November 2026): a copy is signed when its shelf is a signed one, the scan's note puts it in a signed section, or its spine, a sticker or a tag says so plainly ("signed?" and "possibly signed" don't count), on any shelf. A signed copy is valued from signed sales of its title; with none, or where they sold for less, from its unsigned sales, which a signed copy always outsells ("a signature adds to it"). Any other copy is valued from unsigned sales only, and one whose title sold only signed is not pulled. A sale counts as signed when its listing says so: the first-editions table's "Signed?" column flags any listing with "sign" in it ("The Sign of the Four"), so it isn't read.
   - **The scan's note** says which books are signed, not signed, book-club copies or one publisher's, by shelf and landmark books, so it can cover part of a shelf ("Top left shelf 1 is signed up until Asimov books, which aren't signed"). Once every photo is read, one text-only Sonnet call (about a cent) sees the note and each photo's books shelf by shelf, left to right, and names the books it covers (`shelfscan/scan_note.py`). A book in a signed section is treated as on a signed shelf; one the note calls not signed isn't signed, whatever its shelf; a book-club copy is valued from book-club sales. Each photo's results say what the note was taken to mean. Anything else in the note isn't used.
   - **Leatherbound copies with no publisher on the spine** (8 November 2026): on the bookshop's shelves nearly all are Easton Press or Franklin Library, whose spines seldom print their name, and each title sells in several of their editions (standard, deluxe, limited) at very different prices. After the spine feet are read, one Haiku 5.5 call per copy (high effort, about 0.1¢ and 6 seconds) compares the spine with up to five listing photos of its title's sales, Easton and Franklin first (`shelfscan/edition_check.py`), and the copy is valued only from the sales whose photos show its edition. With no match it is listed to check: on rare and extremely rare shelves always, elsewhere when Easton or Franklin sold its title. In a test on the bookshop's shelves Haiku found 5 of 6 matching editions and wrongly matched 2 to 4 of 47 others; Opus made no wrong matches at about 25 times the cost. The listing photos come from an archive in the store (`sales-photos/<eBay photo id>.jpg`, as eBay drops them a few months after a sale), else from eBay. A copy isn't compared when the user names its publisher, in the shelf field ("4=Easton Press") or the scan's note ("the third shelf is Easton Press"), or a sign on the shelf does, which the shelf-finding call reads; a publisher printed on the spine still comes first. Old leatherbound copies are valued from any sales of their title, as before.
   - **Copies valued from first-edition sales** get the same photo comparison (8 November 2026), against three first-edition photos and a book-club, facsimile or later edition's, with a prompt about dust jackets: printings of one edition share a jacket, and a copy without its jacket can't be compared with one. Its answer only adds a line to the card: the spine looks like a first edition's (check the printing), like a book-club copy or a facsimile, or like none of the first editions, with Haiku's reason ("an A.L. Burt reprint in tan cloth"). Values don't change: on 253 such books on the bookshop's shelves (about 0.09¢ each) it caught reprint series and other books valued from first editions, but not book-club copies or facsimiles in the first's jacket, and letting it change values didn't bring the results closer to the bookshop's marks.
   - **Paperback gate:** paperbacks are skipped unless they're on the whitelist or by King, Bachman, Tolkien or Philip K. Dick.
   - **Exclusions:** clear book-club copies and modern reprints are left out.
   - **Minimum value:** a book is flagged only if its matching sales clear the shelf's minimum.
   - **Category rules:** each shelf category has its own rule.

   The rules, frequent authors and watch list live in `data/`. Each Version pins its Sales files and Catalogue.

   **Bindings:** a hardcover without its dust jacket (pictorial boards, plain cloth) is easily read as a paperback at shelf scale, and a paperback is skipped before any later check could see it. So after a first pass of the rules, on rare and extremely rare shelves, a spine skipped as a paperback is looked at again when its author is known and its title, as a hardcover, would be valued from its own sales at or above the minimum, at least one of them not described as a paperback. Sonnet sees those spines enlarged (up to 24 per photo; under half a cent a photo in testing, plus the usual checks of any book it brings back) and says hardcover, paperback or unclear from how each is bound. A hardcover goes back through the rules as one, and then gets every check below that a pull or lead gets; the reading keeps the answer and the format first read (`binding`). The SME approved it on 23 November 2026.

   **Spine feet:** after a first pass of the rules, the feet of the pulls' and leads' spines are read again from enlarged close-ups (up to 36 per photo, about 1–2¢), where publishers, reprint series and book clubs put their names and logos. A book-club logo there (such as Book Club Associates' boxed "bca") or a reprint imprint drops the book, a collectible imprint adds it, and the rules run again. Books lying flat aren't checked.
6. **Notes:** one Opus call per photo, text only (about 9¢ and 40 seconds for 15 books), writes bibliographic notes for each pull and lead from Claude's own knowledge: the first edition (year, publisher and city, UK and US), the points that identify the first printing or valuable issue, and the lookalikes worth less, with a confidence level. Generic advice is left out: the reader is an expert. Web search improved the notes on local and small-press titles in a test, but cost about 10¢ a book, so it isn't used yet.
7. **Output:** the results page, plus `results.json` under the run in the store (linked from the page). The photo has numbered red boxes for pulls, blue for leads, and amber "?" boxes for spines where neither a title nor an author could be read; the page counts the spines read and unreadable, per photo and per shelf. The JSON includes every spine as read, so `tests/replay.py` can re-run new rules on old scans for free.
8. **Feedback.** On Runs, Marked books and an image page, a spine can be marked Should pull or Should not pull,
   with an optional note. Clear removes the answer and keeps the note. A Book belongs to its Capture, so its Mark
   and star follow it between Runs.

**Runs** lists every Run. Open one to see its photos, spine scans and frozen flowchart. **Flowcharts** lists Versions,
what changed in each, and links to the Runs and marked Books they read. **Compare** uses one Before and After pair to view
any two version drawings and the changes between them. It scores As it ran, the latest version, the version it replaced,
and candidates against the SME's marks, including unmarked moves within marked Captures. A replay applies the rules to
saved spine scans and can flag a newly reached paid step. A paid reread reads the photos again.

Photos in one capture are read in parallel. If the app restarts in the middle of a run, the run starts again, and the crops already read cost nothing the second time.

Saved responses are keyed by image and prompt. An interrupted Run can reuse responses from the same attempt.
A Run's Path records edition comparisons attempted through the reader, including cached responses and attempts that stop
during the reader's preflight checks. The spend ledger records charges.

## Cost
- **Claude**, billed to the personal Anthropic key:
  - about 13–22¢ per photo on Sonnet;
  - the second read adds about 20¢ on a shelf like the children's sample.
  - Each run has a $2 cap, and the app stops starting runs for the day at $10, counted from the spend ledger. Both are app settings.
  - **Credit left:** the scan page and each scan's page show about how much credit is left on the whole Anthropic account. Anthropic has no API for the balance, so you type it in once from the Console's Billing page ("Update the credit balance" on the scan page), and the app subtracts everything the account spends from then on. It reads the spending with an Admin API key from the usage report, priced with the app's price table, which matched the Cost API to the cent on a settled day; the Cost API itself leaves out the current day and lags by hours. Type the balance in again after adding credits or an auto-reload, since purchases aren't in the API. The usage report ran 20 minutes and more behind when tested, so it is read only up to an hour ago, and the app's own spending since then comes from its ledger of paid calls (`spend.jsonl`): the app's scans show at once, and other use of the account shows after an hour. The figure is re-read at most every 2 minutes. A model the app has no price for is named next to the figure rather than counted.
- **Azure:** App Service on the Free F1 tier ($0), in Central US, because this subscription has no F1 quota in East US or East US 2, plus a Standard locally redundant storage account (pennies a month at this volume; see Storage).
  - F1 limits: 60 CPU minutes a day, 1 GB of disk, and the app sleeps after about 20 idle minutes, so the first page after a sleep takes 30–60 seconds.

## Storage

Captures, Runs, Books, marks, stars, sales data and Compare use tables. Uploaded photos, results, frozen paths,
generated images and Sales files use the paired blob store. See [DESIGN.md](DESIGN.md) for row keys and ownership.

With `AZURE_STORAGE_CONNECTION_STRING`, both backends use the same account and `SHELFSCAN_CONTAINER` selects the blob
container. A local installation uses the folder `$SHELFSCAN_HOME/store` and its sibling `store-tables`.

## Run locally

Use Python 3.12 and a scratch store. Keep store copies and Sales files outside the public checkout.

```sh
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
unset AZURE_STORAGE_CONNECTION_STRING
export SHELFSCAN_HOME=/path/to/private/local-review
legacy=/path/to/private/legacy-copy
current="$SHELFSCAN_HOME/store"
.venv/bin/python -m tools.copy_tables --source "$legacy" --local "$current" --create --final-copy
.venv/bin/python -m tools.replay --local "$current"
.venv/bin/python -m tools.copy_tables --local "$current" --activate
SHELFSCAN_PASSCODE=local-review SHELFSCAN_INSECURE_COOKIE=1 \
  .venv/bin/gunicorn --bind 127.0.0.1:8765 --workers 1 --threads 8 app:app
```

Use a drained legacy copy that includes the pinned Sales data files. The copy, free replay, and activation above
prepare a writable local store. Browsing and free replay work without an Anthropic key. To run a photo from the CLI, supply the Version's local Sales data store and a separate output
directory. The CLI uses listing photos from the selected local archive. It skips a comparison when the archive has no
usable listing photos.

```sh
.venv/bin/python cli.py photo.jpg --category rare --sales-data-store "$SHELFSCAN_HOME/store" --out var/scan
.venv/bin/python -m tools.replay --local "$SHELFSCAN_HOME/store"
```

## Conversations

The SME can open Conversations from the top bar or use a Discuss link next to a Run, an Outcome or a Flowchart.
Discussing an Outcome attaches both the marked Book and the Run that produced it. Adding a Reference to an
open conversation keeps the draft. Send a Message when you want the Agent to answer. Closed conversations can
be reopened or deleted. Deleting a conversation leaves its Candidates in Compare.

The Agent uses the paired Azure storage connection on the Mac. Use `--local /path/to/store` to work against a
scratch store instead. The commands print JSON. Reading here leaves the SME's unread count alone.

```sh
python -m tools.talk --azure
python -m tools.talk --azure list --all
python -m tools.talk --azure show CONVERSATION_ID
python -m tools.talk --azure show CONVERSATION_ID --photos --steps --books
python -m tools.talk --azure reply CONVERSATION_ID --after MESSAGE_TIME --text "Reply text" --candidate BRANCH
```

The last command previews the answer and reports the current candidate scores and books awaiting replay. A preview
uses one saved release for all its candidate scores. The app uses its deployed release catalogue. During rollout,
the preview can see the newly saved replay before the app reloads. The rollout gate holds replies until the app is healthy.
Use the exact message time from `show`. Use `--at` or `--after` on `show` to read one message or the messages
after that time. Private photos, spine crops, paths and book lists requested from `show` go under ignored
`var/conversations/`. A later command removes those copies when the conversation is deleted.

Get approval before publishing a candidate to live Compare or sending a reply. Confirm the preview and score, then
run the reply from a clean checkout at `origin/main` with `--send`. Use `--candidate` or `--drop` with a candidate's
branch name to attach or remove it. If a newer SME message arrived, read it before replying. For immediate delivery
to open app pages, load `SHELFSCAN_WEB_PUBSUB` from the private `web-pubsub.md` into the CLI's environment. Keep
the connection string out of command history and process arguments. Replies remain saved during a live outage.

The app uses Azure Web PubSub for reply notices. A page reports an unread reply once it has been visible on screen.
Opening a conversation in the app can clear the SME's number. A reply's text can take up to about a minute to load
when the app is asleep.

## Candidate replays

On the candidate branch, append one Version and give it a detailed drawing in `data/flowchart-revisions.json`. The
free replay records the release where the branch left `origin/main`. A replacement under the same candidate name
keeps the Version id. Publishing a chosen candidate as a release uses its same id and effective inputs, with
`SHELFSCAN_CANDIDATE` set to the chosen branch during deploy.

```sh
# From the main checkout, read a private copy outside the public repository.
python -m tools.export_store /private/path/to/store-export
# From the candidate checkout, score against the copy.
python -m tools.replay --local /private/path/to/store-export/store --candidate BRANCH
python -m tools.push_candidate CONVERSATION_ID
```

The push command reads the conversation and checks the candidate branch name. For each unpublished commit it checks
the message, the changed lines, and the paths of changed files, including both paths of a rename. It looks for
attached Book titles and six-word sequences from the SME. It also runs the public repository check.
If it cannot complete the check or finds a match, ask before pushing. Keep shop data out of public Git, including
mark notes, photo ids, titles from other books and text from other conversations.

## Versions, sales data and deployments

- Append a Version in `data/versions.json` when decisions can change. A new or removed flowchart box increments the
  whole number. Changes inside a box increment the minor number. Restore earlier rules by giving them a new Version.
- Store Sales files under new names, register their roles and order using
  `python -m tools.sales_data SET --file sales:NAME --file supplementary:NAME --file catalogue:NAME`,
  and point the Version's `sales_data` at its id. Published drawings, Version ids and Sales data assignments are immutable.
- Use `python -m tests.versions_check` to verify the rule fingerprint. The check prints the new fingerprint for a
  version entry when the rules change. A comment-only tidy-up can update the newest entry’s fingerprint.
- After approval, run `python -m tools.replay --azure --candidate BRANCH` from the candidate's checkout to publish its
  free comparison to the shop's Compare page.
  For a paid candidate, `python -m tools.replay --paid BRANCH` prints the estimate first. Add `--confirm-paid --quote QUOTE` using the returned quotation to start the priced work. Resume a saved job with
  `--confirm-paid` and its original limits. The Mac uses its separate daily ledger.
- `deploy.sh` expects the resources to exist. It checks committed code, verifies a free replay against the pinned
  Sales data, and publishes the replay before sending the archive. It promotes compatible Mac rereads after the
  code deploy succeeds. Set `AZURE_CONFIG_DIR` to the isolated Azure profile and `SHELFSCAN_PRIVATE_DIR` to the
  folder with the private application settings files. The default private folder is the checkout's parent.
- Run `./deploy.sh --missing-tables` with the paired Azure storage connection for the pre-deploy approval.
  A forward deploy creates any missing `conversations`, `messages` and `references` tables. It requires
  `web-pubsub.md`. Ask the shop to stop starting scans and paid rereads and to finish or resume pending work.
  The deploy checks persisted work and puts the paired store into maintenance under the write lock before
  preparing the replay. The current app already honors that gate. The deploy reopens writes after the expected
  release reports healthy. Save the rollout owner printed by the deploy. If a deployment stops, keep the gate in
  place. Once the original deployment has stopped, correct the failure and run
  `./deploy.sh --resume-rollout "$owner"` under the forward deploy approval. It assigns a new owner, so a late
  finish from the original invocation cannot reopen writes. To roll back instead, use the failed-forward
  snapshot command below.
- The preflight names blocking paid rereads. Resume valid work with its original approval and inputs. If every
  unfinished group in a stopped job has lost its priced source, get approval to record that job as terminal, then
  run `python -m tools.deploy_preflight retire-invalid-reread "$partition"` against the paired store. This preserves
  finished results and checks the sources before retiring the work.
- To switch off live updates with approval, run `SHELFSCAN_LIVE=off ./deploy.sh --settings-only`. This stops issuing
  socket URLs, restarts the app, and closes existing connections in the dedicated hub using `web-pubsub.md`.
  If closing connections fails, retry the off command once the service is available. Run the command without
  `SHELFSCAN_LIVE` to restore live updates. Open or return to a page to reconnect and catch up.

Before the first deploy that reads Sales data from the new storage names, copy it with
`python -m tools.migrate_sales_data --azure`. The command copies the old table and files without replacing any different
destination records. It prints counts and checksums and stores a migration receipt. Run it against a private local store
with `--local /path/to/store` to rehearse. The deploy verifies the new table and files against the receipt. Keep the old
`reference/` folder while the pinned rollback build is available.

For rollback, ask users to save their drafts. Stop table writers and drain their active work.
Save an inventory outside the checkout before starting the legacy build and ask users to reload pages opened
before the rollback. The rollback launcher packages the pinned legacy revision `7ed136200708c814609c15ec70cfdf6d3b784bbf`.
That build opens the legacy files left at the switch and writes rollback edits there. Table-only records become available
again after returning to the table app.

```sh
inventory=/private/path/to/inventory.json
python -m tools.copy_tables --azure --snapshot "$inventory"
# From this shell, AZURE_CONFIG_DIR points to the approved isolated Azure profile.
./deploy.sh --rollback "$inventory"
```

If a stopped forward deployment still owns maintenance, use the owner it printed instead of taking an ordinary
snapshot. The snapshot changes the rollout gate to the rollback interval under the same write lock.

```sh
python -m tools.copy_tables --azure --snapshot "$inventory" --from-rollout "$owner"
./deploy.sh --rollback "$inventory"
```

When returning to the table app, stop and drain the legacy writers again. Use a private checkout of the current table
app that contains the historical Git commits for the older Runs. Keep that archive out of any checkout that pushes to
the public repository. Use the same paired store configuration and the saved inventory.

```sh
python -m tools.copy_tables --azure --since "$inventory" --final-copy
python -m tools.replay --azure
python -m tools.copy_tables --azure --activate
./deploy.sh
```

To rehearse rollback locally, keep the `legacy` and `current` folders from the local setup above. Stop the local server and save
a private inventory outside the checkout. Make the rehearsal edits in the same legacy folder, then stop its writers
before running the second block. Use a table-app checkout with any historical commits needed by the replay.

```sh
inventory=/path/to/private/rollback-inventory.json
.venv/bin/python -m tools.copy_tables --source "$legacy" --local "$current" --snapshot "$inventory"
```

```sh
.venv/bin/python -m tools.copy_tables --source "$legacy" --local "$current" --since "$inventory" --final-copy
.venv/bin/python -m tools.replay --local "$current"
.venv/bin/python -m tools.copy_tables --local "$current" --activate
```

Restart the local server with the local Gunicorn command above and reload open pages.

Set `SHELFSCAN_CANDIDATE` when releasing a chosen candidate. The release promotes only that candidate after the
expected build reports ready.

## Known limits
- **Settings apply to the whole scan:** all photos in one scan share the category settings. Use "Different shelves in the photo" (for example `3=signed`) for mixed photos.
- **Box placement:** boxes come from the model's position estimates, and the ruler made them much better. A box can still sit a spine off, so the spine crop on each card is the surer guide.
- **Overlapping photos:** books seen in two overlapping photos aren't merged yet.
- **Terapeak link:** it needs an eBay seller sign-in, and its search format hasn't been checked.
- **Price file:** it has no sales under $50, and its newest sale is from January 2025.
- **Signed shelves:** every readable book is pulled, but few authors have signed sales in the price file, so most are unranked. A table of signature values would fix that.
- **Screenshots:** phone screenshots read much worse than the original photos. Photo B, a screenshot, had 28 of 75 spines unreadable.
