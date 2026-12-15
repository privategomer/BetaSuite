# BetaSuite

BetaSuite finds selected body parts in photos and videos and obscures
them with blur, pixelation, bars, or stickers. Processing runs on your computer.
Detection can miss things, so review results before sharing them.

## Install and get started

- **Desktop app** · Choose the Windows x64 installer, Ubuntu or Kubuntu amd64 DEB, or Fedora x86-64 RPM from [GitHub Releases](https://github.com/privategomer/BetaSuite/releases) when desktop packages are available. Follow the [desktop quick start](docs/quick-start.md) to set up and review your first video and photo. See [Windows installer verification](SETUP.md#verify-the-windows-installer-before-opening-it) and [release notes](CHANGELOG.md)
- **Source and command line** · [Set up from source](SETUP.md), then [run, measure, and troubleshoot](docs/command-line.md). To build the desktop app from a checkout, see the [desktop build instructions](ui/README.md)

## Use the desktop app

Choose the parts and effects in **What to hide**. Add files to **Library**,
choose **Censor**, and follow the job in **Queue**. Under **Result locations**,
use **Play** for a video or **View censored** for a photo. Leave feedback on the
result or choose **Save a copy** to keep it elsewhere. See [how to preview a
look](docs/guides/looks.md) or [what BetaSuite can reuse on a later run](docs/explanations/regeneration.md).

Open **Help** in the app for offline guidance, or browse the [desktop docs](docs/README.md)
and [settings reference](docs/settings/README.md) on GitHub. For optional
machine optimization, follow Measure, Tune, and Verify for the
[desktop app](docs/guides/measure-tune-verify.md) or a
[source checkout](docs/guides/measure-tune-verify-cli.md).

## Project references

- [Detailed configuration reference](CONFIG_REFERENCE.md)
- [Native release checklist](tools/release/RELEASE_ARTIFACTS.md#preparing-publication)

BetaSuite is licensed under the [GNU AGPL v3 or later](LICENSE).
See the [project notice](NOTICE) for attribution and earlier licensing terms,
and the [third-party notices](THIRD_PARTY_NOTICES.md) for bundled components.
