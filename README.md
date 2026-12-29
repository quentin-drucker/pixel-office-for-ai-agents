# Pixel Office for AI Agents

When Claude Code splits a job between several AI agents, you mostly see a list of names. This shows them as people in a
small office: who is working, on what, and who is done. Click one to read its work, send it a message, or let it go.

**[Try the live demo](https://quentin-drucker.github.io/pixel-office-for-ai-agents/)** (made-up agents, nothing to install) · **[Watch the trailer](https://quentin-drucker.github.io/pixel-office-for-ai-agents/trailer.mp4)** (85 seconds, with sound)

[![Two agents at neighboring desks: "Hey Pickle, still on for movie night?" "What are we watching?" "The progress bar."](docs/trailer.webp)](https://quentin-drucker.github.io/pixel-office-for-ai-agents/trailer.mp4)

[![A pixel-art office: Claude at a big desk in front, and below it a row of cubicles, each with a person or a robot, a name plate and a lit board saying what they are doing](docs/office.png)](https://quentin-drucker.github.io/pixel-office-for-ai-agents/)

## What you can do

| | |
|---|---|
| **Watch** | Every agent has a desk, a name and a lit board with its latest step. Screens, poses and boards follow what it is really doing. |
| **Relax** | Agents who are done take a break: coffee (sometimes dropped), a nap on the couch, juggling, a football, a joke about the team lead. The Codex robot has opinions, too. Work always comes first. Neighbors chat while they work, too. That part is made up. |
| **Read** | Click someone for a short summary, the full report, the latest steps and the instructions they were given. |
| **Follow** | Every desk has a checklist of the job and shows what is happening right now. Claude's desk suggests your next message; Tab fills it in. |
| **Open** | See exactly which lines of a file changed, or open it in its usual app. Nothing is ever run. |
| **Notice** | An exclamation mark and an envelope appear when there is an answer you have not seen. |
| **Time** | How long everyone has worked, per step, and how much of it was thinking or running tools. |
| **Talk** | Ctrl+D turns on voice typing. The browser's online service does the listening, after telling you so once. Switch to **Private** to keep your voice on your computer where the browser can, with more mistakes. |
| **Listen** | Quiet office sounds for clicks, messages, arrivals and new answers. The **Sound** button in the top bar turns them off (or press M) and has a volume slider. |
| **Plan ahead** | A battery shows what is left of your Claude plan. Hover for each limit and its reset time. It updates every 5 minutes or on a click, without using any of the plan. |
| **Settings** | The gear changes sound, small talk, movement, notices and more, for one chat or for all of them. |
| **Look** | Screenshots an agent worked with appear beside its steps. Click one to enlarge it and page through all of them. Color codes get a swatch. |
| **Steer** | Message, reassign, stop or fire an agent, or hire a new one. |
| **Get a second opinion** | Have [Codex](https://openai.com/codex/), OpenAI's coding agent, look at the work too. The robot's desk leads to the Codex Wing, where you follow what it checks and read what it found. Only on computers that have Codex. |
| **Talk to Claude** | Click the big desk. It is the same conversation as your chat. |
| **See every chat** | *All offices* shows all open offices on one street, and the earlier ones below, to look back at. A gold tag by its sign tells you when another chat is done. |
| **Go to the chat** | *Open this chat* brings up the chat in the Claude desktop app. Links and commands that only work there carry a purple tag that does the same. |

![The side panel of a finished agent, with a one-sentence result, the full report, quick questions and a message box](docs/panel.png)

## Install

You need [Claude Code](https://code.claude.com) and Python 3.8 or later. In Claude Code:

```
/plugin marketplace add quentin-drucker/pixel-office-for-ai-agents
```

```
/plugin install pixel-office@pixel-office-for-ai-agents
```

Start a new session. The office opens when Claude brings in agents. To open it yourself, type
`/pixel-office:agent-office`. To stop it from opening by itself, type `/pixel-office:agent-office off`.

For a second opinion you also need Codex, signed in with your own account. Then ask Claude for one, or type
`/pixel-office:second-opinion`. Without Codex, its desk stays hidden and everything else works.

## How it works

Claude Code writes a log for every agent. A small Python server on your computer reads those logs and serves one web page.
There are no dependencies and no build step, and the artwork is drawn in code.

- **A click is a request to Claude.** The page cannot control agents itself. It leaves a note, a waiting script wakes
  Claude, and Claude sends the message or stops the agent. That uses a little of your Claude plan; watching uses none.
- **It stays on your computer.** The server listens on `127.0.0.1` only, and every call needs a random key. Before a key
  goes to another office, that office has to prove it already knows it. Agent text is shown as plain text.
- **Codex is the exception.** It runs only when you ask for a second opinion. What it reads then goes to OpenAI and counts
  toward your Codex plan. It cannot change your project: it only reads, or works in a separate copy.
- **A click is never permission.** Anything risky, such as deleting or publishing, still needs your yes in the chat.

## Limits

- An office shows only the agents of its own chat, and that chat has to stay open.
- Claude sees a request between two steps, so an answer can take a while when it is busy.
- A running agent's role, model and effort cannot change. *Reassign* starts a replacement that carries on.
- The logs and the desktop app's chat list are not documented formats, so an update to Claude Code can break parts of this.
- It was built and used on Windows. The automatic tests also run on macOS and Linux, but the page itself has not been looked at there yet.

## Work on it

```sh
python skills/agent-office/tests/test_office.py       # a made-up session, the real server, real requests
python skills/second-opinion/tests/test_codexview.py  # the Codex Wing, with a recorded job
python skills/second-opinion/tests/test_delegate.py   # starting Codex, with a stand-in for it
python site/build.py                                  # the live demo, in _site
```

`skills/` is what gets installed. `site/` adds the demo's made-up agents.

## Sounds

The effects are short edits of free recordings and a few tones made in code, stored inside the page:

- Clicks, steps, paper and box: [Kenney](https://kenney.nl), CC0.
- Door and sliding panel: [Sliding wooden door](https://archive.org/details/SSE_Library_DOORS), USC Cinema sound library, CC0.
- Paper: [Sheet of Paper Movement](https://archive.org/details/Red_Library_Foley_Props_2), USC Cinema sound library, CC0.
- Typing: [Typewriter](https://commons.wikimedia.org/wiki/File:WWS_Typewriter.ogg) recorded by Konrad Gutkowski for Work With Sounds, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), edited.
- Coffee machine: [Water bubbles chortling](https://commons.wikimedia.org/wiki/File:Water_bubbles_chortling.ogg) by stephan, public domain.

The trailer adds original music made for it, and a street scene from public-domain recordings, among them passing cars by Flavien Gillié.

Designed and directed by Quentin Drucker, built with Claude Code. Not affiliated with Anthropic or OpenAI.
