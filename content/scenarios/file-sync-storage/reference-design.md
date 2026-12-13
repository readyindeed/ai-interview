<!-- REFDESIGN-CANARY-dd3e81ccf54f548e -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: file sync and storage

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- 50 million users, 10 GB each on average, files up to 50 GB.
- Sync between one person's devices and shared folders; 30 days of version
  history.
- Changes reach online devices within about 10 seconds.

## Components

1. **Client agent** watches the sync folder, splits files into 4 MB chunks,
   hashes them and keeps a local database of files, versions and chunk hashes.
2. **Block service** stores chunks in object storage keyed by SHA-256; it
   answers "which of these hashes are missing?" and accepts chunk uploads,
   which are resumable per chunk.
3. **Metadata service** on a relational database partitioned by namespace (a
   user's folder or a shared folder): files, versions, chunk lists and a change
   journal with increasing sequence numbers.
4. **Commit:** after all chunks are uploaded, the client commits a new version
   with the version it was based on; the commit is one transaction.
5. **Notification service** holds long-lived connections and tells devices
   that a namespace changed; devices fetch the journal from their cursor.

## Key decisions

- **Content-addressed chunks** for partial uploads and de-duplication.
- **Optimistic concurrency** on commit: a stale base version is a conflict.
- **Conflict copies** instead of silent overwrites.

## Failure handling

- Object storage replicates chunks across three sites (or erasure codes them).
- Interrupted uploads resume from the chunks already stored.
- Metadata database: synchronous replica per partition, point-in-time backups.
