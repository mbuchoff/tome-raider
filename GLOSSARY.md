# Tome Raider

Tome Raider reads photos of a bookshop's shelves and says which books are worth pulling to sell. These are the words for
what it reads, what it decides, and how the shop's specialist judges those decisions.

## Language

### Shelves and runs

**Capture**:
The **Photos** uploaded together and the **Settings** given with them. Its photos never change; uploading the same photos
again with new settings changes the capture's settings, and each **Run** keeps the settings it used.
_Avoid_: upload, scan, job

**Photo**:
One picture of a shelf in a **Capture**.
_Avoid_: image, upload

**Settings**:
What the uploader says about a **Capture**: its **Shelf category**, minimum value, note, and whether to read it twice. One
set covers every **Photo** of the capture.
_Avoid_: options, config

**Shelf category**:
The kind of shelf a **Capture** shows (thrift store, cheap bookshop, rare bookshop, extremely rare, signed), which sets how
strict the rules are.
_Avoid_: category (on its own), shelf type

**Run**:
One pass of a **Version**'s rules over a **Capture**, recording a **Spine scan** and an **Outcome** for each **Book** it read.
_Avoid_: scan, job, walkthrough

**Rerun**:
A new **Run** of a **Capture** that already has one, reading its **Photos** again, whether it is started from the
**Capture** or from **Compare**.
_Avoid_: retry, replay

**Book**:
A book on the shelf in a **Photo** of a **Capture**: one **Book** across every **Run** of that photo, earlier and later, each
of which has its own **Spine scan** of it or misses it. **Marks** and **Book stars** belong to it, so they show in every
**Run** that has a **Spine scan** of it.
_Avoid_: item, entry, spine (on its own)

**Spine scan**:
One **Run**'s read of a **Book** in a **Photo**: its title, author and place. A **Run** may miss a book that another read.
_Avoid_: reading, book (for one run's read), scan (on its own)

**Spine scan id**:
The name of a **Spine scan** within its **Run**: the **Photo**'s number in the **Capture** and the spine's place among the
spines that **Run** found in that photo, such as `1-34`. The same **Book** can have a different id in another **Run**. A photo
the run failed to read keeps its number, so the next photo's spine scans still start `2-`.
_Avoid_: book id, reading id, key, place

**Outcome**:
What a **Run** or a **Replay** decides for a **Book**: **Pull**, **Lead**, not pulled (listed with its reason) or skipped
(not shown), with an estimated value and a reason. It is right for a **Mark** of Should pull when it is a pull or a lead.
_Avoid_: decision, verdict, result, out

**Pull**:
A **Book** the rules say to take off the shelf for sale.
_Avoid_: pick, hit

**Lead**:
A **Book** listed for a look in person because it may be valuable but has no sales to judge it by.
_Avoid_: maybe, lesser-known lead

### Versions

**Version**:
A set of rule changes that could change a **Pull** or a label, named v1, v1.2, v2 and so on, with a date. Every **Run** is
made by one. Once a version has a **Run** or a **Replay**, its name never changes. Going back to earlier rules makes a
new version (for example v7, with v5.1's rules); an earlier name is never used again.
_Avoid_: baseline, SHA, commit, release

**Flowchart**:
The drawing of the steps a **Version**'s rules take a **Book** through. It never changes once its version exists.
_Avoid_: walkthrough, diagram

**Path**:
The steps of the **Flowchart** that one **Book** went through in a **Run**.
_Avoid_: trace, route

**Sales data**:
The **Sales files** and the **Catalogue** that a **Version** reads, each pinned to its exact content. It never changes once
made.
_Avoid_: reference set, price file, reference data

**Sales file**:
One of the bookshop's exports of sold listings, used to value **Books**.
_Avoid_: price file, sales sheet, spreadsheet

**Catalogue**:
The list of works known to be story collections, anthologies or omnibuses, used to recognise one; part of the **Sales
data**.
_Avoid_: collections list, whitelist

**Keep list**:
The collections kept anyway, though the rules skip other collections; part of a **Version**'s rules.
_Avoid_: whitelist

### Judging

**SME**:
The bookseller whose judgment the rules follow, and who places every **Mark**.
_Avoid_: reviewer, expert, user

**Mark**:
The **SME**'s answer on one **Book**, Should pull or Should not pull, with an optional note; a note may also stand alone,
with no answer. Only the latest answer and note are kept. It belongs to the book, not to a **Run**, so it shows in every
**Run** that reads that book.
_Avoid_: verdict, feedback, rating, tag

**Run star**:
A flag on a **Run** worth coming back to.
_Avoid_: favourite, bookmark

**Book star**:
A flag on one **Book**, shown in every **Run** that reads it, separate from **Marks** and **Run stars**.
_Avoid_: favourite, highlight

**Replay**:
A **Version**'s rules run again on the stored **Spine scans** of the **Runs** of **Captures** that hold **Marks**, with no
paid calls.
_Avoid_: rerun, simulation

**Candidate**:
A **Version** not yet deployed, judged through a **Replay** of its branch and, when it changes a paid step, by reading the
marked **Photos** again with its branch's code, which makes no **Run** until it is chosen. Once chosen, it becomes the newest
**Version**, and its paid reads made with the same rules become that **Version**'s **Runs**.
_Avoid_: draft, preview

**As it ran**:
The **Outcomes** a **Run** recorded when it ran, by the **Version** that made it.
_Avoid_: own, original

**Compare**:
Two sets of **Outcomes** side by side, each **As it ran**, a **Version**'s or **Candidate**'s **Replay**, a **Version**'s
**Rerun** of the marked **Captures**, or a **Candidate**'s paid read of their **Photos** before it is chosen: **Marked** books
first, each judged once on each side, on the newest **Run** with a **Spine scan** of it that the side covers, then unmarked
books whose **Outcome** moved in each marked **Capture**'s newest **Run**.
_Avoid_: eval, diff

### Conversations

**Conversation**:
An exchange of **Messages** between the **SME** and the **Agent** about the rules, with the **References** it is about. The
SME starts it, and closes or reopens it. A closed one takes no **Message** or **Reference**, and only a closed one can be
deleted.
_Avoid_: thread, chat, ticket

**Message**:
What the **SME** or the **Agent** wrote in a **Conversation**. It never changes once sent.
_Avoid_: comment, note

**Reference**:
A marked **Book**, a **Run** or a **Flowchart** (a released one or a **Candidate**'s) attached to a **Conversation** as
a whole, not to one **Message**.
_Avoid_: markup, attachment

**Agent**:
The AI assistant that answers the **SME** in a **Conversation** and makes the **Candidates**, run from outside the app.
_Avoid_: bot, assistant
