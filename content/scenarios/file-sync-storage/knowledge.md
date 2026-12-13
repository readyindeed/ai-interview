# Interviewer knowledge: file sync and storage

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Core functions: upload, download, sync changes between a person's devices.
- File limits: maximum file size, storage quota per user.
- Optional features: sharing folders with other people, version history,
  restoring deleted files, previews, search. Each one is a scope decision.
- Durability: losing a stored file is the worst failure; the usual target is
  many "nines" of durability.
- Sync delay: seconds to a minute for a change to reach other online devices is
  usually acceptable.

## Capacity reasoning

- Example: 50 million users with 10 GB used on average is 500 PB of logical
  storage, before replication and de-duplication.
- If each user changes 20 files a day, that is 1 billion changes per day, about
  12,000 per second on average.
- Bandwidth depends on how much of each changed file is uploaded; chunking cuts
  it sharply for large files with small edits.

## Building blocks

- **Metadata service:** files, folders, versions, which chunks make up each
  version, and a change log per user or folder. Needs transactions, because a
  move or a new version touches several records. A relational database
  partitioned by user or namespace fits well.
- **Block storage:** file content split into chunks (for example 4 MB), each
  stored by its content hash in object storage. Identical chunks are stored
  once.
- **Sync protocol:** the client hashes chunks, asks which ones the server lacks,
  uploads only those, then commits a new version in metadata.
- **Notifications:** other devices learn about changes through a long-lived
  connection or long polling, then pull the change log from their last cursor.
- **Client agent:** watches the local folder, keeps a local index of files and
  chunk hashes, and queues changes made offline.

## Conflicts

- A version number of the file the edit was based on lets the server detect
  that someone else changed it first.
- Common resolution for opaque files: keep both, saving one as a conflict copy.
  Automatic merging works only for formats the system understands.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Chunked content-addressed storage with a metadata database

Files are split into chunks stored by hash in object storage; a transactional
metadata database lists each version's chunks. Uploads send only missing chunks;
identical chunks are de-duplicated. The most common design; more moving parts
than whole-file storage.

### Whole-file versions with delta transfer

Each version is stored as a whole object, but the client and server use a delta
algorithm to send only the changed bytes. Simpler storage layout; storage grows
with every version of large files, and de-duplication across files is lost.

### Event log per namespace

Every change is an entry in an ordered log per user or shared folder; devices
replay the log from their last position, and file state is derived from it.
Sync and history become straightforward; the log must be compacted, and
queries about current state need a materialised view.

## Common mistakes

- Storing file content in the metadata database.
- Uploading the whole file after every small change.
- Polling the server frequently from every device for changes.
- Last write wins without telling anyone, silently losing an edit.
- A metadata update that is not atomic, leaving a version that points to
  missing chunks.
