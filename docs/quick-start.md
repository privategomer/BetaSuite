[Desktop docs](README.md) › [Tutorial](README.md#tutorial)

# Install BetaSuite and play your first censored video

Use a short local MP4 and a JPEG or PNG you are comfortable opening and
reviewing. Pick files with a part you want to hide, such as a face. The
pictures below use bundled artwork and a generated test pattern.

## Install and set up

1. In [GitHub Releases](https://github.com/privategomer/BetaSuite/releases), open the
   release that includes the desktop app. Pick the Windows x64 installer, the
   amd64 DEB for Ubuntu or Kubuntu, or the x86-64 RPM for Fedora
2. On Windows, if the release says the installer is unsigned, download
   `SHA256SUMS` from the same release. Use a graphical checksum utility to
   compare the installer's full SHA-256 with the entry for that exact filename.
   Open the installer only if they match. If the documented **Unknown
   Publisher** prompt appears, choose **Run** only if you trust the verified
   release. Stop at a SmartScreen warning, a Windows Security detection, or
   an unexpected warning
3. On Linux, open the package from your file manager with your distribution's
   graphical package installer and choose **Install**
4. Open **BetaSuite** from your app launcher. Keep the option marked
   **Recommended for this computer** (1) and select **Set up** (2).
   This step needs an internet connection. The **Graphics card** option
   can take 20 minutes or more

   ![The setup screen marks the recommended Processor only option with 1 and the Set up button with 2.](images/quick-start/01-setup.png)

5. On **What do you want hidden?**, exposed breasts and vulvas are selected
   to start. Add or clear selections on the figures or under **Body parts**.
   For a face in your clip, turn on its tile and choose **Blur**. The figures
   and tiles sit side by side when there is room. Scroll to see more choices
   or use Tab to reach **Done** or **Skip: hide exposed breasts and vulvas**
   below the choices. **Done** saves your selection. **Skip** saves the two
   starting choices. Setup also prepares the detection and reverse-mode models
6. When **BetaSuite is ready** appears, select **Start**. If setup stops or
   reports a problem, see [Setup could not finish](troubleshooting.md#setup-could-not-finish)

## Check what will be hidden

You can revisit the choices on **What to hide**. Select **Clothed** (1) to
inspect the artwork, then check the matching tile (2) under **Body parts**.
The artwork illustrates your choices using drawn boxes. Use **Go to larger
tile controls** (3) to move focus to the tiles. Choose **Apply** to save your
draft or **Discard** to return to the saved choices.

![What to hide details. Callout 1 marks Clothed, 2 marks the checked Male face tile with a blurred face, and 3 marks Go to larger tile controls.](images/quick-start/02-what-to-hide.png)

## Censor and play the video

1. In **Library**, select **Add files...** (1) and choose your MP4

   ![The Library toolbar with Add files marked as 1.](images/quick-start/03-add-files.png)
2. Wait for the file's row, then check the box beside its name (1)

   ![The sample video row with its selection checkbox marked as 1.](images/quick-start/04-select-file.png)
3. Choose **Preview 20 s** (1) to try a short slice, or **Censor** (2) for the
   full video. Follow the job in **Queue**. If you preview first, [play the
   preview](guides/video-preview.md), then select the video again and choose
   **Censor** for the full run

   ![The Library's run controls with Preview 20 s marked as 1 and Censor marked as 2.](images/quick-start/05-preview-or-censor.png)
4. When the full job is **Done**, select the video's name in **Library**.
   Under **Result locations**, choose **Play** (1) for the censored copy.
   **Original locations** lists the source separately

   ![The completed video drawer with the censored copy under Result locations and its Play button marked as 1.](images/quick-start/06-play-result.png)
5. In **Player**, press **Play** if paused and use the position slider to
   check the result. At a spot that needs attention, choose **Missed something**
   or **Censored too much**, then pick a part or **Not sure** to leave a local
   mark. Use **Back to Library** to return to the drawer. Choose
   **Show result in folder** to locate that exact file or **Save a copy** to
   put a separate copy elsewhere

Review the video before sharing it. The [detector](glossary.md#detector) can
miss a part or hide the wrong one. To try another look, see how to
[compare pixelation strengths](guides/looks.md#compare-pixelation-strength).

## Censor and compare the photo

1. In **Library**, choose **Add files...** and select your JPEG or PNG. Check
   its row and choose **Censor**
2. After the job is **Done**, select the photo's name and choose **View
   censored** under **Result locations**. Use **Show original** and **Show
   censored** to compare the two
3. On the censored side, choose **Missed something** or **Censored too much**
   and pick a part or **Not sure**. Choose **Close photo** to go back

See [Censor and compare photos](guides/photos.md) for choosing a version and
moving between photos. Open **Help** from the app's navigation to read these
guides offline.
