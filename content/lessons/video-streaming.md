---
schema_version: 1
id: video-streaming
scenario_id: video-streaming
version: 2
title: "Lesson: segments, bitrates and the edge"
---

# Segments, bitrates and the edge

Video platforms move more bytes than almost any other kind of system. Two ideas
make it work: cut every video into short segments in several qualities, so the
player can adapt to the network, and serve those segments from caches close to
viewers, so the core system never carries the viewing traffic.

## What to take from this lesson

- How to estimate storage across qualities and outgoing bandwidth.
- What a transcoding pipeline does and how to make it fast.
- How segmented streaming and adaptive bitrate keep playback smooth.
- Why a CDN is required, and how caching differs for popular and rare videos.

## 1. Agree on the scope

Uploading and watching recorded videos is the core. Live streaming is a very
different problem; decide early whether it is in scope. Ask which devices and
networks to support and which qualities to offer. State playback goals: start
within about two seconds and rarely buffer.

## 2. Estimate the two big numbers

- **Storage:** 300,000 hours uploaded per day at about 4 GB per hour is about
  1.2 PB of originals per day, plus the transcoded qualities.
- **Bandwidth:** 5 million people watching at 3 Mbit/s is 15 Tbit/s. No single
  data center serves that; a content delivery network (CDN) does.

Also note that views are very uneven: a few videos get most of them.

## 3. Upload and transcode

Large files should be uploaded in resumable chunks straight to object storage.
A pipeline then transcodes the original into a ladder of resolutions and
bitrates. Cutting the video into pieces and transcoding them in parallel keeps
processing time short; publishing a low quality first lets viewers watch sooner.

## 4. Stream in segments

Each quality is cut into segments of a few seconds and listed in a manifest.
The player downloads segments one by one over plain HTTP. Because each segment
is a separate download, the player can pick a different quality for the next one.

**Adaptive bitrate:** the player measures how fast segments arrive and how much
video is buffered. When the network slows, it picks a lower quality instead of
pausing; when the network improves, it moves back up.

## 5. Serve from the edge

Segments are ordinary files, so CDN edge caches can store them near viewers.
Popular videos stay cached; rarely watched ones are fetched from the origin when
needed. For a sudden spike, make sure many simultaneous misses for the same
segment reach the origin only once.

## 6. Mistakes to avoid

- One big file per quality, so the player cannot switch.
- Video bytes passing through application servers.
- Uploads that restart from zero after a dropped connection.
- Transcoding a long video as one sequential job.

## Practise

Start the video streaming scenario and try to cover, in order: scope and
playback goals, storage and bandwidth, the path from upload to segments on a
CDN, and what happens during a viral premiere.
