# Design a Web Crawler

A search team needs a fresh copy of a large part of the public web to build its
index. Design a crawler that starts from a list of known pages, downloads them,
finds the links on each page and follows them to discover more pages.

The search team expects:

- billions of pages;
- pages fetched again from time to time, so the copy stays reasonably fresh;
- a crawler that behaves well towards the sites it visits.

Start by asking about the requirements you need before you design anything.
You decide what content is collected, how fast the crawl runs and which
trade-offs you accept.
