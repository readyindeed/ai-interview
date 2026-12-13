# Design Search Autocomplete

A search engine wants to show suggestions under its search box while people
type. After each keystroke, the box should show a few likely completions of what
has been typed so far, based on what other people search for.

The search team expects:

- billions of searches per day, and many keystrokes per search;
- suggestions that appear fast enough to keep up with typing;
- suggestions that reflect what people are searching for lately.

Start by asking about the requirements you need before you design anything.
You decide how suggestions are matched and ranked, how fresh they must be and
which trade-offs you accept.
