[Desktop docs](README.md) › [Tutorial](README.md#tutorial)

# Install BetaSuite and play your first censored video

Use a short local MP4 you are comfortable opening and reviewing. For this
walkthrough, the clip should contain a body part the app can detect and that you
want to hide, such as a face.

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
4. Open **BetaSuite** from your app launcher. On the setup screen, keep the
   recommended **Engine packages** choice and select **Set up**. This step needs
   an internet connection. The **Graphics card** option can take 20 minutes or
   more to download and install
5. On **What do you want hidden?**, choose the parts to hide. For a face in your
   test clip, turn on the matching face tile and leave its look at **Blur**.
   Choose **Done**. **Skip: hide exposed breasts and vulvas** saves that pair
   instead. Setup also prepares the detection and reverse-mode models
6. When **BetaSuite is ready** appears, select **Start**. If setup stops or
   reports a problem, see [Setup could not finish](troubleshooting.md#setup-could-not-finish)

## Censor and play the video

1. In **Library**, select **Add files...** and choose your MP4. Wait for its row
   to appear
2. Check the box beside the file, then select **Censor**. Follow the job in
   **Queue** as it goes from finding parts to censoring the video
3. When the job is **Done**, open the video's row by selecting its name. Under
   **Results**, choose **Play** for the censored copy
4. In **Player**, use **Play** if paused. Use the position slider to check where
   the selected part appears. Use **Save as...** beside the result in
   **Library** if you want a copy in another folder

You now have a censored video. Review it before sharing it, since the
[detector](glossary.md#detector) can miss a part or hide the wrong one.
To see how changing a look affects the result, [compare pixelation strengths](guides/looks.md#compare-pixelation-strength).
