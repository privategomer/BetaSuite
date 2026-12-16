[Desktop docs](../README.md) › [How-to guides](../README.md#how-to-guides)

# Process a watched folder

1. In **Library**, open **Watched folders**. Select **Watch a folder...** and
   choose a folder that contains your source files
2. Wait for the files to appear or choose **Look for changes now** at the top
   of **Library**. Wait for **Finished checking watched folders** after
   **Checking watched folders…**. New files may still be read after the
   check finishes. The [watched folder](../glossary.md#watched-folder) brings
   files into the Library while leaving them where they are
3. Use **Kind**, **Status**, and the other Library filters to find the files you
   want. Check the rows, then select **Censor**. Watching indexes files as they
   arrive. Checking rows and choosing **Censor** starts processing
4. In **Queue**, follow the current stage. You can pause or resume a job, reorder
   waiting jobs, or cancel a job. When a job finishes, open a file's row and
   inspect **Result locations**. If a folder or result is missing, see
   [Troubleshooting](../troubleshooting.md#files-from-my-folder-are-missing)

Open **Running options** or **Library options** below the queue for more
settings, including [how often to scan](../settings/catalog_scan_interval_seconds.md).
To stop adding files from a folder, use **Stop watching**. The Library keeps
its run history and video type pins.

## Manage the whole queue

- **Pause all** holds waiting jobs and any jobs you add later. The active job
  pauses at its next safe point and keeps its checkpoints. The queue stays
  paused across an app restart
- **Resume all** releases the hold, resumes paused work and puts restored jobs
  after the jobs already waiting
- **Cancel all** asks for confirmation before cancelling unfinished jobs,
  including restored jobs. The active job can take until its next safe point
  to stop. Completed outputs and detection checkpoints are kept. If the queue
  was paused, it stays paused

Expand **finished jobs** to see all results the queue still remembers, including
cancelled and stopped jobs. Use **Play** or **Play preview** for a video
or **View** for a photo. **Back to Library** in the player or **Close photo**
in the viewer returns you to the originating Queue control when it is available.

## Let subfolder names choose a video type

Before adding a folder, check **Folder names choose the video type (as an
uncensored_vids folder did)** if you use matching subfolder rules. Select a
video's name to see the **Video type** and why it was chosen. Set the type
there to pin it for a particular video, or use **Auto** to go back to the
[normal selection order](../explanations/precedence.md#which-video-type-is-used).

## Leave a long queue running

When closing the window during a job, choose **Keep running in the background**
if the tray is available, or **Pause and close** to resume the saved job next
time. If you continued in the background, use **Show BetaSuite** in the tray
to reopen the window.
