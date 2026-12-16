[Desktop docs](README.md) › [How-to guides](README.md#how-to-guides)

# Troubleshoot BetaSuite

## Setup could not finish

Check the connection and the free space shown on the setup screen, then choose
**Try again**. A stopped or interrupted download can continue when you reopen
the app. If graphics-card setup failed, choose **Set up for the processor
instead** when offered, or go **Back** to choose **Processor only**. If it fails
again, note the error code and the log folder shown on the screen.

## The engine stopped or will not start

Check the status strip for a message and choose **Restart engine** if offered.
If you are still in first-run setup, choose **Start the engine again**. A new app
or engine crash notice may name a local crash-report folder. Check **About** for
the version after the engine starts. Keep the code and relevant log details
when reporting the issue.

## An installed app update could not finish

If your installed build shows **App updates** in **About**, use **Check for
updates** and **Review available update** to see the official release and its
installer. Under **Prepare offline recovery**, select the official installer
for your installed version. For an offline update, bring both matching
installer packages and the published checksums from the official releases.
Enter the installed package's full SHA-256 if BetaSuite asks for it, and
choose **Choose local package and verify**. Wait for confirmation that the
recovery package is staged. Then close the app, stop any command-line jobs,
and run the new installer.

On Linux, BetaSuite makes a verified private copy and reuses it if it still
passes verification. The installer you selected keeps its permissions.
If the action fails, check the app log for the reason. If the log says an
existing staged installer cannot be reused, find the exact file named in
the message. If it is a regular file you own and can
safely move, move that file out of the recovery folder and select the
official installer again under **Prepare offline recovery**. If the named
item is shared, belongs to someone else or is a link, ask your administrator
for help.

When reopening BetaSuite, review any requested runtime or model downloads.
Use **Later** to postpone a download. If activation fails, retry when connected
or close BetaSuite and check the recovery log named on the screen. Once the
app shows **What this update will regenerate**, review the cost and select
**Continue to BetaSuite**.

## Linux refuses an update or reinstall because of permissions

Close BetaSuite and stop any jobs. Find the exact file or folder in the
installer details or app log. If it is a link, belongs to another user,
is shared on purpose or might have been changed by someone else, leave it
alone and ask your administrator for help.

For an item you own and trust, open **Properties** in your file manager
and select **Permissions**. Remove write access for **Group** and **Others**.
If the message requires a private recovery folder, remove all access for
those two groups. Keep your own permissions. Apply the change only to the
named item, never to its contents, then retry the installer.

## Files from my folder are missing

In **Library**, clear filters that might hide the item. Open **Watched folders**
and check that the folder is readable. Reconnect a drive or network share,
then choose **Look for changes now**. Hashing new files waits while a job is
running. Wait for **Finished checking watched folders**, then allow any new
files to finish being read. If the check fails, reconnect the folder or
restore read access and try again. If the check cannot be confirmed, wait
for the engine to be ready and retry. If you moved the file, use
**Add files...** to add its new location. If the content matches, the
Library can find the same item and its history.

## My job is waiting or stopped

In **Queue**, check whether another job is running, or whether this job is
paused. Choose **Resume** for a paused job. For a stopped job, check the
reported error and the file's **Runs** history under its Library details.
If another app or command-line run is using the same library, let it finish
before trying again.

## The job says it has nothing it can hide

Open **What to hide**. In **Hide the parts**, choose at least one part the
selected [model can find](guides/looks.md#change-models). In **Reverse mode**,
choose **Censor this part** or **Trigger effect** for a detectable part.
Check the trigger rules in advanced settings if you use inherited choices. To
obscure the background even without activation, set **Frames with nothing
found** to `obscure`. Choose **Apply** and submit the job again.

If a completed run in **Queue** reports **0 qualifying trigger intervals**,
read whether the whole-picture effect stayed off or the **Frames with nothing
found** setting kept it on. This can happen even if the detector finds parts.
See [how reverse mode activates the effect](guides/looks.md#show-selected-parts-through-an-obscured-frame)
to check the settings that run used.

## I changed a look and still see the old result

Check that you chose **Apply** in **What to hide** and that the change has
taken effect if it was queued. Select the source in **Library**, choose
**Censor**, and open the new entry under **Result locations**. If the change
applied but had no effect on that part, check [which setting wins](explanations/precedence.md)
and [what regenerates](explanations/regeneration.md).

## The result missed a part or hid too much

Check the selected parts in **What to hide** and whether your current
[model can detect the part](guides/looks.md#change-models).
Review a short representative clip with **Preview 20 s** before rerunning a long
video. On the censored result, choose **Missed something** or
**Censored too much** to keep a local record. See
[how to change an existing result](guides/change-result.md).

## A result is deleted or will not open

Open the item's details in **Library**. Check the exact output under
**Result locations** and the input under **Original locations**. A file
can still show a completed run after its result was deleted. If the source
is available, select it and choose **Censor** to make the result again.
Use **Retry photo** if the restored photo still needs reloading. For a
present video that fails in **Player**, use **Show result in folder** to
find that file and try it in your usual player.

## Runs are slower than expected

Read the status strip for a slowdown reason. In **Performance**, check **Right now**,
**Speed now**, and **What past runs measured**. The app may yield when the computer
is busy, on battery, or low on memory. Use **Full speed anyway** if the computer
can spare the resources. The memory guard has its own control.

Check **This computer** to see whether detection can use the graphics card. For
a processor-only setup, try a short preview before a long run. When the computer
is idle, **Optimize for this computer** can measure and propose faster settings.
Follow the [desktop guide to measure, tune, and verify](guides/measure-tune-verify.md)
to review the proposal and check a second run. For a source installation, use
the [command-line workflow](guides/measure-tune-verify-cli.md).

## The disk is full or I want to remove local traces

Open **Storage** to check free space, what each category uses, and the cost of
clearing it. Start with items such as thumbnails or look previews that are
quickly recreated. Saved detections and unfinished renders take longer to redo.
If you change **Cache folder**, restart BetaSuite to use it. The old cache is
listed separately afterward.

Use **Clear history** in **Storage** to preview what would be removed by time
range and category. Review the selected items and whether files go to the
system trash or are permanently deleted. Removing Library or feedback rows
deletes that catalog information permanently. Source media and completed
outputs stay in their folders.

Installed builds that show **Uninstall app data** in **About** keep app data
by default. To remove that data with the app, choose **Remove my app data at
uninstall**, close BetaSuite, and use your system's app or package manager
within 15 minutes. Original media and completed outputs stay in place.
