<!-- REFDESIGN-CANARY-8e0e0739aa575085 -->
<!-- Report-only. This file must never reach the interviewer prompt or any
     interview event. The marker above lets tests and evals detect a leak. -->

# Reference design: video streaming platform

One valid design among many. Reports compare the candidate's design with it,
and accept alternatives that meet the same requirements.

## Assumptions

- Video on demand only; no live streaming. Qualities from 240p to 1080p.
- 300,000 hours uploaded per day; 5 million concurrent viewers at peak.
- An upload is watchable in low quality within 10 minutes.

## Components

1. **Upload service** issues pre-signed URLs; the client uploads the original
   in resumable chunks straight to object storage.
2. **Processing pipeline:** an upload event creates a job; a splitter cuts the
   video into 10-second pieces; transcoding workers (autoscaled, reading from a
   queue) encode each piece into the quality ladder; a packager writes 4-second
   segments and manifests to object storage.
3. **Metadata service** stores videos, owners, processing state and manifest
   locations in a relational database with a read cache.
4. **CDN** serves manifests and segments from edge caches, with an origin
   shield in front of object storage.
5. **Player** uses adaptive bitrate: it starts at a low quality for a fast
   start and moves up as its buffer fills.

## Key decisions

- **Segmented HTTP streaming** with manifests enables adaptive bitrate and CDN
  caching.
- **Parallel chunk transcoding** keeps processing time short.
- **Low quality first:** 360p is published as soon as it is ready; higher
  qualities follow.

## Failure handling

- A failed transcoding piece is retried up to three times, then the job is
  flagged; other pieces are not redone.
- CDN miss storms: request collapsing at the origin shield so one miss per
  segment reaches object storage.
