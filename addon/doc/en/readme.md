# WinMate 1.1.1: user guide

## What WinMate does

WinMate is an NVDA add-on for managing Windows from the keyboard. Everything is in one menu and in the command palette.

- Programs: install, update, remove, freeze versions, move your list of programs to another computer.
- System: computer information, processes, startup, quick settings, a check of the PATH variable.
- Maintenance: clean up unneeded files, check and repair system files.
- Services and sound: manage Windows services and restart the sound quickly.
- Network: check the connection, choose DNS servers, clear the DNS cache, reset the network.

## Requirements

- Windows 10 or Windows 11, any edition.
- NVDA 2024.1 or later.
- WinGet for the Programs section. If it is missing, WinMate offers to install it. The Microsoft Store is not needed. WinGet requires Windows 10 version 1809 or later.

## First steps

1. Press NVDA+N, open Tools, then WinMate.
2. Choose Command palette, type a few letters, for example "audio", and press Enter.
3. Assign your own keys: NVDA menu, Preferences, Input gestures, category WinMate. The add-on has no default keys, so it does not conflict with other programs.

## How the windows work

- F5 refreshes the data, F2 says the state of the current operation, Escape cancels the operation or closes the window.
- The Status field can always be reached with Tab. It is not read by itself.
- You can use other programs during a long operation. The report opens when you return to the WinMate window.
- Only one operation that changes something runs at a time. Lists and reports can still be opened.
- The request for administrator rights appears only when it is needed. If you decline, nothing changes.

## Programs

### Install a program

Type a name and press Enter. A list of programs opens. Choose one and press Enter to install it. The button About the program shows the publisher, the licence and the web site. WinGet compares the checksum of the file before installing it.

### Update programs

Check programs with Space and press Update selected. The button Skip this program goes on to the next one. A report opens at the end. Update NVDA itself from its Help menu: an update from here would stop speech.

### Remove a program

Type a part of the name in the filter field, press Down arrow to move to the list and press Remove. NVDA and WinGet cannot be removed here. The list has all installed programs, also those from the Microsoft Store and from ordinary installers. Parts of Windows and libraries of other programs are marked as protected.

### Freeze program versions

A frozen program is not updated until you unfreeze it.

### Save and restore the list of programs

Save the list to a JSON file and open it on another computer. WinMate selects the programs that are missing there. Only the names of programs from the WinGet catalogue are saved, without settings or personal files.

### Install or update WinGet

WinMate downloads WinGet from the official Microsoft page on GitHub, checks the Microsoft signature and installs it. The download is about 250 megabytes.

### Repair WinGet source

Helps when search and updates report a damaged source.

## System

### About this computer

Windows edition and build, processor, memory, disks, battery, running time and NVDA version. The text can be copied.

### Processes

- Close politely asks the program to close, and it may offer to save your work.
- End task, or the Delete key, stops the program at once. Unsaved work is lost.
- Restart Explorer helps when the taskbar or the desktop is frozen.
- NVDA, other screen readers and important Windows processes are protected.

### Programs that start with Windows

Every line says whether the program is switched on or switched off. The button is called Switch off or Switch on and changes together with the selected line. Space does the same. If another program changes the state, the list is updated by itself. The entry is not deleted, so you can always switch it on again.

### Quick settings

File name extensions, hidden files and the power plan.

### Check the PATH variable

Shows missing and repeated folders. Changes nothing.

## Maintenance

### Clean up Windows

WinMate counts the files first and deletes nothing. Select what you need and confirm. In temporary folders, files younger than one day stay, files in use are skipped, and links to other folders are not followed. Deletion is permanent.

### Check Windows system files

Start with the quick DISM check. If damage is found, repair the image, then run SFC. The repair can take up to forty minutes. Do not switch the computer off.

If WinMate says that Windows Update does not have some files, connect installation media of the same Windows edition, language and build. Open a command prompt as administrator and run `DISM /Online /Cleanup-Image /RestoreHealth /Source:WIM:E:\sources\install.wim:1 /LimitAccess`. Replace E with the letter of your media and 1 with the number of your edition. The command `DISM /Get-WimInfo /WimFile:E:\sources\install.wim` lists the numbers.

## Services and sound

### Windows services

The list can be filtered by name and state. Services that Windows, sound or the network cannot do without cannot be stopped.

### Restart Windows audio

Use it when the sound has disappeared. NVDA is silent for a few seconds. It is a good idea to assign a key to this command in advance.

## Network

### Network check

Shows connections, addresses, the router, DNS servers and response times. For this check WinMate sends short requests to the router and to the server 1.1.1.1.

### DNS servers

Choose a connection and a DNS service. Automatic returns to the settings of the router. The full network reset is here too: it needs a restart.

### Clear the DNS cache

Helps when a site has moved and does not open.

## Settings

NVDA menu, Preferences, Settings, category WinMate.

- Progress of long operations: quiet tones, speech, both or off.
- Volume of the tones and the time between them.
- Language of the programs you install.
- Time limits for search and installation.
- History of operations.
- A check for a new version when NVDA starts, and the button Check for updates now.

## Updating WinMate

After NVDA starts, the add-on checks the releases page on GitHub. If there is a new version, a window opens with the list of changes and three buttons.

- Update downloads the new version, checks its checksum and installs it. Then NVDA offers to restart.
- Skip this version does not offer it again. WinMate will tell you about the next one.
- Close leaves the decision until the next start of NVDA.

If there is no new version or no internet, WinMate says nothing. You can check by hand with the command Check for WinMate updates in the menu or the palette. GitHub sees only an ordinary network request, no information about you is sent.

## Safety and privacy

- WinMate does not collect or send information about you.
- The history of operations stays on your computer, in the NVDA configuration folder. It can be switched off.
- WinMate is completely disabled on the Windows sign-in screen and in User Account Control prompts.
- Administrator commands are never written to disk, so another program cannot replace them.

## Troubleshooting

- No administrator rights: the operation needs an administrator account or password.
- The program is running: close it and repeat the update.
- An installation ran out of time: raise the limit in the WinMate settings.
- PowerShell is restricted by your organization: operations with administrator rights may be unavailable. Contact your administrator.
- Unexpected error: open the NVDA log and attach it to your report. Check it for personal data first.

## What is new in version 1.1.1

- End task and Close politely work when the program has restarted since the list was read.
- Remove a program shows all installed programs, not only those that the WinGet catalogue knows.
- When DISM cannot find healthy files, WinMate explains the reason and what to do.
- Fixed the remaining errors in the NVDA log in lists with check boxes.

## What is new in version 1.1.0

- The startup window shows the state of every program, and the button names its action: Switch on or Switch off.
- WinMate is updated through GitHub and offers a new version after NVDA starts.
- Fixed an error that could close NVDA after the Processes window was closed.
- Fixed errors in the NVDA log when the list of updates was empty.
- After a repair of the Windows image WinMate advises you to run the full check again.

## What is new in version 1.0.0

- The code of the add-on has been written again from the beginning.
- Lists of processes, services, startup and network open almost at once and do not load the system.
- The interface is available in English, Russian and Kazakh.
- An installation never starts without your choice in the list.
- The result of every change is checked. Cancellation and errors are reported as they are.
- Explanations of WinGet errors have been corrected.
- Tones are rarer and quieter, and the status no longer interrupts speech.
- Check the PATH variable, Install or update WinGet and Repair WinGet source can now have their own keys.
- Keys assigned in earlier versions still work.
