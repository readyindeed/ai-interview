---
schema_version: 1
id: file-sync-storage
scenario_id: file-sync-storage
version: 1
title: "Lesson: chunks, versions and conflicts"
---

# Chunks, versions and conflicts

A sync service promises two things: your files are safe, and the same files
appear on every device. Keeping that promise with large files, unreliable
networks and people who edit offline leads to a few ideas that come up again
and again: split files into chunks, keep metadata separate from content, and
treat every change as a new version.

## What to take from this lesson

- Why file metadata and file content belong in different stores.
- How chunking makes uploads of large, slightly changed files cheap.
- How other devices learn about a change.
- How to detect and handle two edits of the same file.

## 1. Agree on the scope

The core is uploading, downloading and syncing between one person's devices.
Sharing with other people, version history and restoring deleted files are
separate scope decisions. Ask about the largest file and the storage per user.
Durability matters most: losing a file is far worse than a sync that is a few
seconds late.

## 2. Estimate

Fifty million users with 10 GB each is 500 petabytes. That much content belongs
in object storage, not in a database. If each user changes 20 files a day, the
service handles about 12,000 changes per second, which the metadata store must
absorb.

## 3. Split metadata from content

- **Metadata:** file names, folders, versions, and the list of chunks in each
  version. Small, structured and updated in transactions.
- **Content:** the bytes, split into chunks of a few megabytes, each stored under
  the hash of its contents. Identical chunks are stored only once.

To upload a change, the client hashes its chunks, asks the server which ones it
does not have, uploads only those, and then records the new version. A one-page
edit in a 2 GB file uploads one chunk, not the whole file.

## 4. Tell the other devices

Each change is added to a change log with an increasing number. Devices keep a
long-lived connection (or long polling) to hear that something changed, then ask
for every entry after the last number they processed. A device that was offline
does the same when it reconnects.

## 5. Handle conflicts honestly

Each edit records which version it was based on. If the server already has a
newer version, two edits happened in parallel. Silently keeping the last one
loses work. A common answer for documents the system cannot merge is to keep
both, saving one as a clearly named conflict copy.

## 6. Mistakes to avoid

- File content in the metadata database.
- Uploading the whole file after a small change.
- Every device polling the server every few seconds.
- Last write wins without telling anyone.

## Practise

Start the file sync scenario and try to cover, in order: scope and durability,
storage and change rate, metadata against content and how a change travels, and
what happens when two offline edits meet.
