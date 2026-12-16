# ![](https://raw.githubusercontent.com/scanmem/scanmem/main/gui/GameConqueror_48x48.png) GameConqueror

Game Conqueror is a graphical game cheating tool under Linux; a frontend for scanmem.


## Requirements

```
libscanmem (latest version)
Python (2.x / 3.x)
PyGObject
GTK+ 3
policykit
```

## Usage

The interface is similar to the Windows-only Cheat Engine.

- Select the process of the game by clicking the computer icon at the top left
  * The "Applications" tab has only applications and games. The "Processes" tab has everything
  * The list is kept updated while it is open
  * The filter also searches the full command which is shown when hovering over a process
  * Look in the "Processes" tab if a game is missing, e.g. because it is run by a script or Java
- Enter a value to search in the Value entry, then press Enter or the scan buttons
  * Check supported syntax by clicking the help icon next to the 'Value' input
  * Choose how to compare with "Scan Type". More types are available after the first scan, e.g. "Increased value"
  * "Value between..." shows a second Value entry. Both limits are included
  * With "Exact Value" the full search syntax can be used in the Value entry, e.g. `> 5`
  * Choose the data type and the search scope before the first scan. The memory regions that will be scanned are shown below the scope
  * "Start" and "Stop" limit the scan to a range of addresses. Both addresses are included. Click "Choose region..." to set the range to memory regions of the process
  * Regions that a previous scan could not read are shown in a warning color in that list, with the status "Not readable"
  * The range goes back to all addresses when another process is selected because memory addresses usually change when a game is restarted
  * Click the help icon next to the data type for an explanation of each type and its other names
  * Number of matches will be shown in 'Found: XX' at topleft
  * Matches will be displayed in the left list if there are not too many
  * Values that changed since the last scan are shown in bold red. They go back to normal if the old value returns
- Click "Undo scan" to go back to the matches from before the last scan, e.g. after a typo
  * This can be repeated, with a separate history for each tab. There is no redo
  * After very large scans the oldest steps are dropped to save memory. The last scan can always be undone
- Use tabs to search for several values at once
  * Each tab has its own matches, scan type, data type, search scope, and address range. The process and the list below are shared
  * Open a tab with the '+' button or Ctrl+T, and close it with its 'x' or Ctrl+W
  * Rename a tab with a double-click, its context-menu, or F2
  * Drag a tab to move it. Switch tabs with a click or Ctrl+PageUp/PageDown
  * Selecting another process clears the matches in all tabs
- Add a candidate address to the list below by double-click on it or use the context-menu
- There you can edit description, value, and lock it.
- Click the settings icon at the top left to choose the theme, the language, and the columns of the scan results
  * Check the columns to show. Drag them or use the arrow buttons to change their order. "Address" and "Value" are always shown first
  * "Previous" is the value during the last scan

## Screenshot

![](https://raw.githubusercontent.com/scanmem/scanmem/main/gui/screenshot.png)

## Authors

WANG Lu            <coolwanglu(a)gmail.com>
Andrea Stacchiotti <andreastacchiotti(a)gmail.com>

## License

GPLv3
