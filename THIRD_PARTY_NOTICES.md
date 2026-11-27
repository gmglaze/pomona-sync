# Third-party notices

## rustunes (MIT)

`pomona/core/atcsync.py` (the sync session) and `pomona/core/grappa.py` (signing of the operation file) are
Python ports of parts of [rustunes](https://github.com/fbiba/rustunes), adapted for an iPod touch synced by
iTunes for Windows. rustunes is distributed under the MIT License:

```
MIT License

Copyright (c) 2026 Feim Biba

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Libraries Pomona depends on

| Library | License | Used for |
|---|---|---|
| [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) | GPL-3.0 | USB connection, pairing, file access (AFC) and service sessions with the device |
| [mutagen](https://github.com/quodlibet/mutagen) | GPL-2.0-or-later | reading and writing ID3 tags |
| [Pillow](https://github.com/python-pillow/Pillow) | MIT-CMU (HPND) | cover images |
| [cryptography](https://github.com/pyca/cryptography) | Apache-2.0 or BSD-3-Clause | AES, HMAC and SHA-1 for the signing step |
| [pywebview](https://github.com/r0x0r/pywebview) | BSD-3-Clause | the desktop window (Microsoft Edge WebView2) |

Because Pomona is distributed together with pymobiledevice3, Pomona as a whole is licensed under the GPL-3.0.

## Online services

- Apple's public iTunes Search API: catalogue titles, explicit flags and covers (can be switched off).
- [lrclib.net](https://lrclib.net): published lyrics, used only to count strong words; the lyrics are never stored,
  shown or logged (can be switched off).
