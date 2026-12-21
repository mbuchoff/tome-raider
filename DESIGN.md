# Captures, Runs, feedback and conversations

The [glossary](GLOSSARY.md) defines the terms used by the app. Blob and table clients come from the same store
configuration. The local folder stand-in stores each table row as a separate JSON file.

## Tables

| Table | PartitionKey | RowKey | Contents |
|---|---|---|---|
| captures | capture | capture id | Creation time, original photo names and SHA-256 hashes, current settings, merged capture redirect |
| runs | run | run id | Capture id, Version id, commit, status, times, settings snapshot, cost and counts |
| books | capture id | Book id | Run id and spine scan id where the Book was last marked or starred |
| marks | mark | capture id and Book id | Optional Boolean answer, note, date |
| stars | run or book | Run id or capture id and Book id | Date |
| salesdata | sales data id | file name | File role, order, SHA-256, count and sale dates |
| compare | version, candidate, reread job or label reservation | generation, Run and spine scan id, job key or about | Replay outcomes and paths, reread progress, reserved labels and the release a candidate started from |
| conversations | conversation | conversation id | Title, open or closed, last agent reply visible to the SME |
| messages | conversation id | UTC timestamp at microsecond precision | Sender and text |
| references | conversation id | Book key, Run id or Version id with its kind | The key identifies the attached item |

Values with nested data use JSON text. Run and capture settings are stored once each. Results contain each spine scan
in photo order. A spine scan id uses its Capture photo number and its position among the readings of that photo.

A Book is made when its first mark or star is saved. The app reserves exact matches from that Book's recorded Run,
then matches other Runs by photo, shelf, overlap and title. Feedback changes hold the capture lock across matching
and writes. A Book with neither a mark nor a star is ignored. A Clear replaces the mark row without its answer and
keeps the note.

## Files and Versions

The Capture keeps original photos under `captures/<capture>/photos/`. A Run keeps results and frozen paths next
to each other under `captures/<capture>/runs/<run>/`, with generated images in `files/`. The worker publishes the
files before setting the Run's final status. A restarted Run records the Version the worker actually uses.

A Version names a committed drawing and the private sales data it used. The drawing's nodes name the destination of
each answer. A frozen path stores the steps of each spine scan and the run's counts. Historical paths use saved results
and are labelled as worked out. An early Run before a card-only addition stores the absent nodes with its paths.

## Compare and rereads

Each replay writes its rows under a new generation prefix. A conditional update of the about row publishes that
generation. Readers load one generation and retry if publication completes while they read it. Existing labels are
reserved separately so a failed deployment cannot give an already issued label to a different Version.

Each side chooses the newest Run of a marked Capture that it covers and that reads the Book. Only Books both sides
can score contribute to the joint score. An unmarked move uses a spine scan from a Run covered by both sides.
Reach warnings list newly reached paid steps separately from the replay path.

A paid job tracks each Capture and its saved settings before queuing a read. A compatible finished Run can satisfy a
job item. The ledger is checked before each fresh read and a malformed ledger pauses the job. Successfully completed
shop rereads are ordinary Runs. A Mac candidate instead keeps its artifacts in the candidate namespace until a
successful deployment promotes the matching reads. Candidate settings, photo fingerprints, source Runs and version
metadata must match before promotion.

## Conversations

The website and the agent's command share validation and the write lock used by feedback and capture consolidation.
A message timestamp is later than the last message even if the writers' clocks disagree. The list projects only
the message sender and timestamp to derive the newest message and unread reply. The app saves a reply's seen state
only when its page reports the exact timestamp. A Web PubSub notice carries the conversation id. The signed-in app
reloads conversation text and state over HTTP.

The conversation row is written last when starting and removed last when deleting. An interrupted start stays out of
the list, and an interrupted delete can be retried. Agent replies save idempotent reference changes before the message.
Closing prevents new messages and reference changes. Consolidation moves attached Books using the same mapping as
their marks, including Books attached to a closed conversation.

A Flowchart Reference keeps the same Version id as a Candidate moves into the release list. Publication checks id
ownership under a shared publisher lock and stores the candidate's detailed drawing separately from the drawing used
to score a replay.
