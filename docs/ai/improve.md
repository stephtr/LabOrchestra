---
description: Bring the lab's own device and service files up to date with what a newer LabOrchestra offers, from the list in .laborchestra/improvements.md.
---
# Improve the lab's device files

A device file keeps working when LabOrchestra is updated; it just does not use what came later (for example a drop-down of serial ports in the dialog for adding the device). The server notices this for every device that runs: each worker checks its class when it starts, and the server writes what applies to `.laborchestra/improvements.md` in the workspace, one section per file, with the reason and, at the end, what each improvement means and how to make it. The list is rewritten whenever a device starts; it lists only files of this workspace (not the shipped drivers, which come with LabOrchestra, and not C# plugins).

## Working through it

1. Read `.laborchestra/improvements.md`. If it does not exist or lists nothing, there is nothing to do.
2. Take one file at a time. Read the explanation of each of its items at the end of the list, then the file itself.
3. Make the change the explanation describes, and only that. Keep the options, their names and defaults, the state and the actions as they are: devices that are configured with this file must keep working with the same `devices.json` entry.
4. If an item does not fit the file (the check guessed wrong, or the lab wants it this way), do not change the code: add a comment line of its own anywhere in the file, `# laborchestra: skip <id> (why)`, for example next to the option it is about. Several ids are separated by commas; the text after them is the reason, for the person who reads the file later. The list then shows the file under "Kept as they are".
5. Check that the file still works: restart **every device that uses the file** (the list says which: "Used by"; MCP `restart_device`, or Restart on the Devices page), then `get_problems` and `get_logs`; or run it in a terminal with `laborchestra dev <file>`. When the devices have started again, the file's items are gone from the list.
6. Tell the person what you changed, per file, so they can review it before they commit it. Several devices may use one file: say which.

Do not change files that are not listed, and do not reformat a file while you are in it. If the server is not reachable, the list may be old: say so, and still make the changes it lists.
