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
installer. Under **Prepare offline recovery**, select and verify the official
installer for your current version before closing BetaSuite and running the
new installer. Stop any command-line jobs before installing.

When reopening BetaSuite, review any requested runtime or model downloads.
Use **Later** to postpone a download. If activation fails, retry when connected
or close BetaSuite and check the recovery log named on the screen. Once the
app shows **What this update will regenerate**, review the cost and select
**Continue to BetaSuite**.

## Files from my folder are missing

In **Library**, clear filters that might hide the item. Open **Watched folders**
and check that the folder is readable. Reconnect a drive or network share,
then choose **Look for changes now**. Hashing new files waits while a job is
running. If you moved the file, use **Add files...** to add its new location.
If the content matches, the Library can find the same item and its history.

## My job is waiting or stopped

In **Queue**, check whether another job is running, or whether this job is
paused. Choose **Resume** for a paused job. For a stopped job, check the
reported error and the file's **Runs** history under its Library details.
If another app or command-line run is using the same library, let it finish
before trying again.

## I changed a look and still see the old result

Check that you chose **Apply** in **What to hide** and that the change has
taken effect if it was queued. Select the source in **Library**, choose
**Censor**, and open the new entry under **Results**. If the change applied
but had no effect on that part, check [which setting wins](explanations/precedence.md)
and [what regenerates](explanations/regeneration.md).

## The result missed a part or hid too much

Check the selected parts in **What to hide** and whether your current
[model can detect the part](guides/looks.md#change-models).
Review a short representative clip with **Preview 20 s** before rerunning a long
video. In **Player**, mark the issue with **Missed something** or
**Censored too much** if you want to keep a local record. See
[how to change an existing result](guides/change-result.md).

## A result is deleted or will not open

Open the item's details in **Library** and check **Results** and
**Where it is**. A file can still show a completed run after its result was
deleted. If the source is available, select it and choose **Censor** to
make the result again. If the result is present but fails in **Player**,
try the saved file in your usual player to help identify a decoding issue.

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
