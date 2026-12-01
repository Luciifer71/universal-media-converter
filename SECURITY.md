# Security Policy

## Supported versions

Security fixes are released for the latest version of Universal Media Converter
on [PyPI](https://pypi.org/project/universal-media-converter/). Please update with:

```bash
pip install --upgrade universal-media-converter
```

## Reporting a vulnerability

Please **do not open a public issue** for security problems.

Report them privately through GitHub instead:
[Report a vulnerability](https://github.com/Luciifer71/universal-media-converter/security/advisories/new)

Include what you ran, what happened, and the UMC, Python and FFmpeg versions.
Do not attach private media files; describe them or share a small test file instead.

You can expect an acknowledgement within a week. Confirmed problems are fixed in a
new release, and reporters are credited unless they prefer otherwise.

## How UMC handles your files

- Everything runs locally on your computer. UMC never uploads files or connects to the internet.
- UMC starts FFmpeg directly with a list of arguments, never through a shell, so file
  names cannot inject commands.
- Problems inside FFmpeg itself (for example in a decoder) should be reported to the
  [FFmpeg project](https://ffmpeg.org/security.html). Keep FFmpeg up to date.
