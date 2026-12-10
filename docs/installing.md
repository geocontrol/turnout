# Installing Turnout

This guide is for the person in your group who will run Turnout on their own
computer. You don't need to know anything technical. If you get stuck, the
last section says what to send when you ask for help.

Turnout runs on **your computer only**. Nothing about your events or the
people who sign up is sent anywhere, except to the event platforms you choose
to publish to.

## Before you start

- A Mac, a Windows PC, or a computer running Ubuntu 24.04.
- About 200 MB of free space.
- Permission to install apps on the computer. On a work laptop you may need
  to ask whoever looks after it.

## 1. Download

Go to **<https://github.com/geocontrol/turnout/releases/latest>** and, under
**Assets**, click the file for your computer:

| Your computer | Download this file |
|---|---|
| Mac | `Turnout-<version>.dmg` |
| Windows | `Turnout-<version>.msi` |
| Ubuntu 24.04 | `turnout_<version>-1.ubuntu-noble_amd64.deb` |

`<version>` is a number like `0.1.0`. Ignore `latest.json` and the "Source
code" files: those are for computers, not people.

## 2. Install

### On a Mac

1. Open your **Downloads** folder and double-click the `.dmg` file. A window
   opens showing the Turnout icon and your Applications folder.
2. Drag the **Turnout** icon onto the **Applications** folder.
3. Close that window. In Finder's sidebar, find the disk called **Turnout**
   and click the eject button next to it.
4. Open **Applications** and double-click **Turnout**.
5. The first time, your Mac asks whether you're sure you want to open an app
   downloaded from the internet. Click **Open**.

> **Version 0.1.0 only:** this first version is not signed with an Apple
> certificate yet, so your Mac will refuse to open it at step 5 and show a
> warning instead. To open it anyway: open **System Settings**, go to
> **Privacy & Security**, scroll down to the message about Turnout, and click
> **Open Anyway**. You only have to do this once. Later versions are signed
> and won't need it.

### On Windows

1. Open your **Downloads** folder and double-click the `.msi` file.
2. **Windows will warn you.** Turnout's Windows installer is not signed yet
   (it will be once Turnout has been tested with groups), so Windows
   SmartScreen shows a blue box headed **"Windows protected your PC"**.
   It has only a **Don't run** button at first. To carry on:
   1. Click **More info**. The box now shows the app's name and
      "Publisher: Unknown publisher".
   2. Click **Run anyway**.

   This is the warning Windows shows for any app it hasn't seen many people
   install. It doesn't mean anything is wrong with the file, as long as you
   downloaded it from the address in step 1.
3. Follow the installer: click **Next**, then **Install**. Turnout installs
   for you only, so it doesn't need an administrator password.
4. Click **Finish**. Open Turnout from the **Start** menu.

### On Ubuntu 24.04

1. Open **Terminal** (press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>T</kbd>).
2. Type this, using the name of the file you downloaded, and press
   <kbd>Enter</kbd>:

   ```
   sudo apt install ~/Downloads/turnout_0.1.0-1.ubuntu-noble_amd64.deb
   ```

   Type your password when asked (nothing appears as you type), then type
   <kbd>y</kbd> if asked to continue.
3. Open Turnout from your list of applications.

## 3. What you'll see

Turnout opens **in your web browser**, in a new tab. That tab is Turnout: you
create events, add platforms and see sign-ups there. You don't need to be
online to use it, only to publish or fetch sign-ups.

A small **Turnout icon** also appears in the menu bar (Mac, at the top of the
screen) or the system tray (Windows, at the bottom right; Ubuntu, at the top
right). Click it for:

- **Open Turnout**: opens the tab again if you closed it.
- **Reveal log**: shows Turnout's log, for when something goes wrong.
- **Quit Turnout**: stops Turnout completely.

Closing the browser tab does **not** stop Turnout. It keeps running quietly
until you choose **Quit Turnout**. Opening Turnout again just opens another
tab.

## 4. Where your data is kept, and backing it up

Everything Turnout knows, your events and the names and email addresses of
everyone who signed up, is in one folder:

| Computer | Folder |
|---|---|
| Mac | your home folder → `Library/Application Support/Turnout` |
| Windows | `C:\Users\<you>\AppData\Local\Turnout` |
| Ubuntu | your home folder → `.local/share/turnout` |

You don't need to open it. Turnout shows the exact folder on its
**This computer** page: the link at the top of every Turnout screen.

**If the computer is lost or breaks, so is the data.** So back it up:

1. In Turnout, click **This computer**.
2. Under **Back up**, leave **Include saved platform access** unticked, and
   click **Back up now**.
3. A dated `.zip` file is saved in the `backups` folder inside the folder
   above. Copy it somewhere safe, such as a USB stick kept by another member
   of the group.

The backup holds the names and email addresses of everyone who signed up.
Look after it as you would a membership list.

To **restore**, or to move Turnout to another computer: install Turnout
there, open **This computer**, choose the file under **Restore**, and click
**Restore from this file**. Turnout saves a copy of what was there first, so a
mistake can be undone. Unless you ticked the box when backing up, you'll need
to add your platform access (Eventbrite and the others) again afterwards.

## 5. Updating

When a new version is out, Turnout shows a notice at the top of its screens.
Download the new file (step 1) and install it the same way (step 2), over the
top of the old one. Your events and sign-ups stay where they are.

Turnout checks for new versions at most once a day, by asking GitHub. That
tells GitHub your computer's internet address and which version you have, and
nothing else. You can turn the check off on the **This computer** page.

## 6. Removing Turnout

- **Mac:** quit Turnout, then drag it from **Applications** to the Bin.
- **Windows:** quit Turnout, then go to **Settings → Apps → Installed apps**,
  find Turnout, and choose **Uninstall**.
- **Ubuntu:** quit Turnout, then in Terminal: `sudo apt remove turnout`

Removing the app **leaves your data folder in place**, so reinstalling picks
up where you left off. To remove the data too, back it up first if you might
want it, then delete the folder in section 4.

## If something goes wrong

- **Turnout won't open.** Restart the computer and try again. On a Mac, check
  the note under the Mac steps above.
- **The browser says it can't connect.** Turnout may have stopped. Open it
  again from Applications or the Start menu.
- **Asking for help.** On the **This computer** page, click **Open the log**,
  copy everything into an email, and say what you were doing. The log
  contains no passwords or keys.

If Turnout won't start at all, there's a check you (or someone helping you)
can run, which writes a short report called `self-test.txt` into the data
folder in section 4:

- **Mac:** in Terminal,
  `/Applications/Turnout.app/Contents/MacOS/Turnout --self-test`
- **Windows:** in the **Start** menu, right-click **Turnout** and choose
  **Open file location** (twice, if it opens a folder of shortcuts) to find
  `Turnout.exe`. Open Command Prompt, drag `Turnout.exe` into its window,
  type a space and `--self-test`, and press <kbd>Enter</kbd>.
- **Ubuntu:** in Terminal, `turnout --self-test`

Attach `self-test.txt` to your email.
