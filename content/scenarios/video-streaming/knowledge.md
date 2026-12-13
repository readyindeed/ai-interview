# Interviewer knowledge: video streaming platform

Technical facts, acceptable alternatives, trade-offs and common mistakes for
this scenario. It grounds the interviewer's judgment. It is not a model answer:
many different designs are valid.

## Requirements worth clarifying

- Core functions: upload a video, watch it.
- Devices and networks: phones, browsers, TVs; slow and changing mobile
  bandwidth.
- Qualities: for example 240p up to 1080p or 4K.
- Optional features: live streaming, comments, likes, recommendations, search,
  offline downloads, subtitles, content protection. Each one is a scope
  decision; live streaming in particular changes the design a lot.
- Playback: start within about two seconds, rare buffering.
- Processing time: how soon an upload must be watchable (minutes, not hours).

## Capacity reasoning

- Example: 300,000 hours uploaded per day. At about 4 GB per hour for a 1080p
  original (roughly 9 Mbit/s), that is about 1.2 PB per day of originals; a
  ladder of five qualities from 240p to 1080p adds roughly as much again.
- Viewing: 5 million concurrent viewers at an average of 3 Mbit/s is 15 Tbit/s
  of outgoing bandwidth, which only a CDN can serve.
- Views are very uneven: a small share of videos gets most views, while most
  videos are rarely watched.

## Building blocks

- **Upload:** resumable, chunked uploads of large files directly to object
  storage, often through pre-signed URLs, so application servers do not carry
  the bytes.
- **Transcoding:** convert the original into several resolutions and bitrates.
  Splitting the video into chunks and transcoding them in parallel shortens
  processing time. A queue of jobs, workers that scale, and retries for failed
  chunks.
- **Segmented streaming:** each quality is cut into short segments (2 to 10
  seconds) listed in a manifest. The player downloads segments over HTTP.
- **Adaptive bitrate:** the player measures throughput and buffer level and
  picks the quality of the next segment, so it can drop quality instead of
  stopping.
- **CDN:** segments are cached at edge locations near viewers; popular videos
  stay in cache, rare ones are fetched from the origin on demand.
- **Metadata:** titles, owners, processing state and segment locations in a
  database, served through a cache.

## Acceptable alternative designs

Each of these can meet the requirements. Judge how well the candidate explains
and defends the one they chose, not which one it is.

### Pre-transcode every quality

Every upload is transcoded into the full quality ladder as soon as it arrives.
Viewers always find every quality ready; storage and processing cost grow with
every video, including those almost nobody watches.

### Popularity-based transcoding

Uploads first get a small set of qualities; more qualities (and better
compression settings) are produced only when a video starts to get views.
Saves storage and compute for the many rarely watched videos; a video that
becomes popular suddenly briefly lacks its best qualities.

### Just-in-time packaging at the edge

One high-quality encoding per resolution is stored, and segments and manifests
for different streaming formats are packaged on request at the edge or origin,
then cached. Less storage for format variants; more compute on the delivery
path and a more complex origin.

## Common mistakes

- Streaming one large file per quality instead of segments, so the player cannot
  switch quality.
- Serving video from application servers instead of a CDN.
- Uploading through application servers in one request with no resume.
- One transcoding job per video with no parallelism, so long videos take hours.
- Ignoring that most videos are rarely watched when planning storage.
