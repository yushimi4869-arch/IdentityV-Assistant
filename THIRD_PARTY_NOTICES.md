# Third-party components

Current first-party source and releases starting with v0.1.7 are licensed under
GPL-3.0-only, Copyright (C) 2026 WaltomAdaam2. This does not replace third-party
licenses, copyright notices or grants. Archived v0.1.0-v0.1.6 installers retain
the notices distributed inside those binaries; copying a historical installer
to a different release repository does not rewrite its contents or license.

The installer includes `engine/_internal/THIRD_PARTY_LICENSES.txt`, generated
from the installed Python dependencies, locked Rust crates, and production
JavaScript packages. This conservatively includes some build-only dependencies.
The Python runtime license and PyInstaller bootloader distribution exception
are included. PyInstaller's exception permits distribution of non-free programs.

The optional, independently installed login component is
[KKeygen/idv-login](https://github.com/KKeygen/idv-login), currently integrated
against [v6.3.2-stable](https://github.com/KKeygen/idv-login/tree/v6.3.2-stable).
Its original [GPL v3 license](https://github.com/KKeygen/idv-login/blob/v6.3.2-stable/LICENSE),
authors and notices remain applicable. The assistant does not claim authorship
of its login protocol implementation. The component is downloaded separately;
it is not embedded into the assistant's first-party code.

Launcher artwork, Identity V names, logos and game screenshots belong to their
respective rights holders. See [launcher artwork sources](frontend/public/launcher/SOURCES.md).
The application's GPL grant does not relicense those materials or user-imported
map packs. Map-pack authors retain their rights; obtain their permission before
redistributing their work.

The map archives bundled from v0.2.0 are the supplied 2026-11-05 S0 and 2026-11-06 S1 collections.
Their input packages, merge procedure and original-rights boundary are documented
in [the bundled map inventory](assets/journal/README.md). Floor-selector reference
images in `assets/templates/journal/` are crops of supplied Identity V screenshots;
the same game-artwork rights apply.

## IDV-auto embedded snapshot

`idv-auto/` is an embedded snapshot of the IDV-auto project (the user's local
upstream checkout; no public remote is configured for it), Copyright (C) 2026
yushimi4869-arch (IDV-auto authors), licensed **GPL-3.0-only**. It entered this
repository through the user's own commit `8795b52`; the upstream repository does
not contain this assistant's source.

Sync is one-way from the upstream project through `scripts/sync_idv_auto.py`. Do
not edit the embedded copy in place and expect the change to persist: fixes belong
upstream and arrive through the sync script.

Game screenshots, recognition templates, wiki text and other game-derived assets
retain their original rights and are not relicensed by GPL-3.0-only. The
assistant's first-party GPL grant does not extend to them. See
[ADR 0004](docs/adr/0004-journal-merge-and-vendored-sync.md).

The optional OpenCV FFmpeg video plugin is excluded from this installer; image
processing and screen capture do not require it. Shapely includes GEOS under
LGPL-2.1. This component remains under its original license, including rights to
modify and redistribute them and to reverse engineer the application for
debugging modifications to those components. Their shared libraries remain
separate files in the engine installation and can be replaced with compatible
modified versions. No application license restriction overrides these rights.

The installation includes the unmodified GEOS 3.13.1 sources and Shapely 2.1.2
sources/build scripts in `engine/_internal/third-party-sources/`, with SHA-256
checksums and upstream provenance in `SOURCES.txt`. The build rejects a changed
Shapely/GEOS version until its corresponding-source archive is updated.

Upstream source and build instructions:

- OpenCV wheels and their bundled FFmpeg build: https://github.com/opencv/opencv-python
- FFmpeg: https://ffmpeg.org/download.html
- Shapely wheels: https://github.com/shapely/shapely
- GEOS: https://libgeos.org/usage/download/
- Python: https://www.python.org/downloads/source/
- PyInstaller: https://github.com/pyinstaller/pyinstaller

The exact component versions and original notices are listed in the generated
file. The included source archives, rather than these links alone, accompany
the redistributed GEOS library.

Interface icons use Lucide from the Iconify collection (https://github.com/iconify/icon-sets).
Original ISC and MIT notices are included in `assets/icons/LUCIDE_LICENSE.txt`.

## Markdown rendering

The frontend uses [react-markdown](https://github.com/remarkjs/react-markdown) under the [MIT license](https://github.com/remarkjs/react-markdown/blob/main/license), with its unified/remark dependencies retaining their own package licenses. Release content is rendered as React elements; raw HTML and embedded images are disabled.

## Bundled UI fonts and Windows DirectML runtime

The self-hosted subsets in `frontend/public/fonts/SourceHanSansSC-*.woff2` are generated from Noto Sans SC / Source Han Sans SC (SIL Open Font License 1.1) via `frontend/scripts/make_fonts.py`. On Windows builds, the OCR engine optionally links `onnxruntime-directml` (MIT License) instead of CPU-only `onnxruntime`; exact versions and full license texts are emitted into `engine/_internal/THIRD_PARTY_LICENSES.txt` at release build time.
