# Changelog

All notable changes to Universal Media Converter are listed here.
The project follows [Semantic Versioning](https://semver.org/).

## 0.3.0

### Added

- `--size 25MB` fits a video (two-pass encoding) or audio file into a size limit.
  The resolution is lowered automatically when the limit is too small for good quality,
  and the result is checked and retried smaller if needed.
- `--resize 720p`, `1080p`, `4k`, `50%` or `1280x720` for video and images. Never
  enlarges or distorts, and works for portrait phone videos.
- `--start` and `--end` to keep only part of a video or audio file, cut exactly.
- `--verbose` shows the exact FFmpeg commands, for bug reports.
- Every conversion shows the size before and after, and the resolution when it changes.
- Security policy, code of conduct and Dependabot updates for CI.

### Changed

- Sizes are shown in decimal units (1 MB = 1,000,000 bytes) everywhere, matching `--size`.
- CI uses the Node 24 versions of the GitHub Actions.

### Verified

- Phone photos with EXIF rotation are saved upright (tested for 90°, 180° and 270°).
- File names with accents, emoji and non-Latin scripts work on every platform.

## 0.2.0

First public release.

### Added

- Original quality by default: streams are copied untouched when possible,
  lossless formats stay lossless, otherwise maximum-quality settings are used.
  Every conversion reports the resulting quality.
- Automatic fallback to re-encoding when a direct copy fails.
- Audio conversion: MP3, WAV, FLAC, AAC, M4A, OGG and Opus.
- Image conversion: JPG, PNG, WebP and BMP, including frames from videos
  and embedded album art.
- `--at` to choose the moment of a video saved as an image.
- MKV output keeps every audio, subtitle and attachment track.
- More video formats: MKV, MOV and WebM.
- `umc batch` to convert whole folders, `umc formats` to list formats and presets.
- Format shortcut: `umc convert video.mov mp3`.
- `--overwrite`, safe temporary files and clean Ctrl+C cancellation.
- Install instructions for FFmpeg on Windows, macOS and Linux.
- MIT license.

## 0.1.0

- Initial development version: MP4 video conversion with presets and `umc info`.
