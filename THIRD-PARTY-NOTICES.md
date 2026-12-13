# Third-party notices

Scarlett CLI itself is licensed under the GNU General Public License, version 2 only; see [LICENSE](LICENSE).

The source in this repository contains no third-party code. The standalone downloads (the `.tar.gz`, `.zip`,
`.pkg`, `.deb` and `setup.exe` files on the Releases page) also contain the following. Their licence texts are in
the `licenses/` folder of each download.

| Component | Licence | Text in the download |
| --- | --- | --- |
| [libusb](https://libusb.info/) 1.0.x | LGPL-2.1-or-later | `licenses/libusb-LGPL-2.1.txt` |
| [pyusb](https://github.com/pyusb/pyusb) | BSD-3-Clause | `licenses/pyusb-BSD-3-Clause.txt` |
| [Python](https://www.python.org/) and the libraries it bundles | PSF License Agreement and the licences it lists | `licenses/Python-LICENSE.txt` |
| [PyInstaller](https://pyinstaller.org/) bootloader | GPL-2.0-or-later with the PyInstaller bootloader exception | `licenses/PyInstaller-COPYING.txt` |

**libusb** is a separate library file inside each download, at `scarlettcli/_internal/libusb/`. You may replace it
with your own build of libusb; Scarlett CLI loads whichever file is there. libusb's source code is at
<https://github.com/libusb/libusb>. The macOS download carries libusb built from the release source tarball; the
Linux download carries the libusb from the Ubuntu release it was built on; the Windows download carries the libusb
DLL published in the [libusb-package](https://github.com/pyocd/libusb-package) wheel.
