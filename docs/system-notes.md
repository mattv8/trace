# System notes

System notes are one text that holds for all your projects: the parts you have,
the connectors you use and how you like boards made. Trace asks connected agents
to read it when they start work on a project, but clients may not follow that guidance. It lists
what you have, not how many.

## Set them up

1. In Trace, open the menu in the top bar and select **System notes…**. It is in
   the menu's Agents group.
2. Select **Copy prompt** and paste the prompt into your
   [connected agent](byoh.md).
3. Send the agent photos of your parts, such as drawers, bags or kits. It lists
   what it can read and asks about the rest.
4. Answer its questions about connectors and boards. Read the draft, and tell the
   agent to save it.

The notes now appear on the **System notes** page. To write them yourself instead, select
**Start from an outline**. It starts with one heading for each topic.

You can also start in the agent. While there are no system notes, Trace tells
connected agents to offer this once when they start work on a project, and
`project_inspect` repeats the offer. If you never want system
notes, tell the agent to save the line `No system notes wanted.`. That suppresses
the setup guidance. Clients that list a server's prompts show **Set up
system notes** and **Add parts to system notes**.

## Add parts later

Send your agent a photo of the new parts and ask it to add them to your system
notes. The **System notes** page has a prompt for this too, under **New parts?**. The agent
is asked to show you the lines before it saves them.

Trace doesn't receive or keep photos. They go to your agent's own chat:

- **From a phone:** the Claude and ChatGPT apps reach Trace only if it's on the
  internet.
- **With an agent on a computer:** move the photo to that computer first.

The agent's model must be able to read images. If it can't, send a list.

## What to include

| Topic | What belongs there |
|---|---|
| Parts on hand | Parts grouped by kind, with value range, package or family, such as "Resistors, 0805: E12 set, 10 Ω to 1 MΩ" |
| Connectors and wiring | What boards should use for batteries, supplies, sensors and programming, with pin order and wire colors |
| Board standards | What every board should have, such as mounting holes, test points or a power LED |
| Making and buying | How you solder, the smallest package you like, your board maker and suppliers |
| Working with me | Units, parts to avoid, and what agents should ask first |

Leave out what you have nothing to say about, and don't store secrets. The text
can have up to 32,000 characters, in simple Markdown: headings, lists, bold,
code and links.

The notes are preferences, not checks. What you say for a board goes first. An
entry proves nothing about a part's ratings or pinout, and Trace doesn't check
what you have.

## Change them and go back

Select **Edit** on the **System notes** page. A draft stays while you use other pages of
Trace, but not when you reload or close the tab. Most browsers ask first if you
have unsaved changes; on a phone they may not. **Cancel** asks before it discards
your changes. If an agent saves in the meantime, Trace shows which lines changed,
and you choose **Replace with mine** or **Keep theirs**.

Trace keeps the last 50 versions with their time and writer. Under **Versions**,
select **View** to see what an earlier version would change, then **Use this
version**. This saves it as a new version. If it has the same text as the current
one, Trace says so.

## Who can read and change them

- **With accounts**, everyone has their own system notes. Only you and the
  agents you connected can read or change them in Trace. Your notes are available
  to your connected agent in every project it opens for you,
  also in projects that others share with you.
- **Without accounts**, there is one text for the whole store. Everyone who can
  open Trace, and every connected agent, can read and change it.

Agents are told to save only what you agreed to. Trace can't check that, but
**Versions** shows each change by an agent.

People with access to the server's files or backups can read system notes.

## Tools for agents

| Tool | Use |
|---|---|
| `system_notes` | Read the text, its version and what belongs in it |
| `system_notes_save` | Save with the version that was read, either as `edits` (a list of `find` and `replace` pairs; each `find` has to occur exactly once) or as a whole new `text` |

Version 0 means that nothing was ever saved. A save with an old version, or with a
`find` that doesn't fit, is refused and changes nothing.
