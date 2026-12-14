[Desktop docs](README.md) › [Tutorial](README.md#tutorial)

# Install BetaSuite and play your first censored video

Use a short local MP4 you are comfortable opening and reviewing. Pick a clip
with a part you want to hide, such as a face. The pictures below use bundled
artwork and a generated test pattern.

## Install and set up

1. In [GitHub Releases](https://github.com/privategomer/BetaSuite/releases), open the
   release that includes the desktop app. Pick the Windows x64 installer, the
   amd64 DEB for Ubuntu or Kubuntu, or the x86-64 RPM for Fedora
2. On Windows, if the release says the installer is unsigned, download
   `SHA256SUMS` from the same release. Use a graphical checksum utility to
   compare the installer's full SHA-256 with the entry for that exact filename.
   Open the installer only if they match. Proceed past the documented
   unknown-publisher prompt only if you trust the release. Stop at a
   SmartScreen warning or if Windows Security reports a threat
3. On Linux, open the package from your file manager with your distribution's
   graphical package installer and choose **Install**
4. Open **BetaSuite** from your app launcher. Keep the option marked
   **Recommended for this computer** (1) and select **Set up** (2).
   This step needs an internet connection. The **Graphics card** option
   can take 20 minutes or more

   ![The setup screen marks the recommended Processor only option with 1 and the Set up button with 2.](images/quick-start/01-setup.png)

5. On **What do you want hidden?**, choose the parts to hide. For a face in
   your clip, turn on the matching face tile and choose **Blur**. Choose
   **Done**. **Skip: hide exposed breasts and vulvas** saves those two
   choices. Setup also prepares the detection and reverse-mode models
6. When **BetaSuite is ready** appears, select **Start**. If setup stops or
   reports a problem, see [Setup could not finish](troubleshooting.md#setup-could-not-finish)

## Check what will be hidden

You can revisit the choices on **What to hide**. Select **Clothed** (1) to
inspect the artwork, then check the matching tile (2). The figure previews
your selection. Use **Go to larger tile controls** (3) to move focus to the
tiles. If you make any changes, choose **Apply**.

![What to hide details. Callout 1 marks Clothed, 2 marks the checked Male face tile with a blurred face, and 3 marks Go to larger tile controls.](images/quick-start/02-what-to-hide.png)

## Censor and play the video

1. In **Library**, select **Add files...** (1) and choose your MP4

   ![The Library toolbar with Add files marked as 1.](images/quick-start/03-add-files.png)
2. Wait for the file's row, then check the box beside its name (1)

   ![The sample video row with its selection checkbox marked as 1.](images/quick-start/04-select-file.png)
3. Choose **Preview 20 s** (1) to try a short slice, or **Censor** (2) for the
   full video. Follow the job in **Queue**. You can [play a preview from
   Library or Queue](guides/video-preview.md) before committing to the full run

   ![The Library's run controls with Preview 20 s marked as 1 and Censor marked as 2.](images/quick-start/05-preview-or-censor.png)
4. When the full job is **Done**, select the video's name in **Library**.
   Under **Results**, choose **Play** (1) for the censored copy

   ![The completed video drawer with the censored copy under Results and its Play button marked as 1.](images/quick-start/06-play-result.png)
5. In **Player**, press **Play** if paused and use the position slider to
   check the result. Use **Save as...** beside the result in **Library** if
   you want a copy in another folder

Review the video before sharing it. The [detector](glossary.md#detector) can
miss a part or hide the wrong one. To try another look,
[compare pixelation strengths](guides/looks.md#compare-pixelation-strength).
For still images, see [Censor and compare photos](guides/photos.md).
