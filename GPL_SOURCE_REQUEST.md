# Request for the complete corresponding source code (GPL / LGPL), Swann SWIFI-SE3KPT

**Status: DRAFT, NOT SENT.** The camera's owner sends it. Fill in every `[PLACEHOLDER]` first.
Notes for the sender are at the end. This is a letter template, not legal advice.

---

[OWNER NAME]
[STREET ADDRESS]
[POSTCODE, CITY]
[COUNTRY]
[E-MAIL ADDRESS]

To: Swann Communications, Legal / Open Source Compliance
[SWANN POSTAL ADDRESS - from swann.com or the product packaging]
[SWANN E-MAIL ADDRESS FOR LEGAL OR OPEN-SOURCE REQUESTS, if one is published]

Copy to: Living Style (the manufacturer of the camera, as named in its firmware)
[LIVING STYLE POSTAL OR E-MAIL ADDRESS, if known]

[DATE]

**Subject: Request for the complete corresponding source code of the GPL and LGPL software in the
Swann SWIFI-SE3KPT camera firmware**

Dear Sir or Madam,

I own a Swann SWIFI-SE3KPT Wi-Fi pan/tilt camera, bought on [PURCHASE DATE] from [RETAILER]
(serial number / device ID on the label: [SERIAL NUMBER]; firmware version as shown in the Swann
app: [FIRMWARE VERSION, if known]).

The firmware of this camera contains software licensed under the GNU General Public License
version 2 (GPL-2.0), the GNU General Public License version 3 (GPL-3.0) and the GNU Lesser General
Public License version 2.1 (LGPL-2.1). The firmware itself contains neither the licence texts nor
a written offer for the source code. [CONFIRM BEFORE SENDING - keep the one sentence that is true
and delete the others (see the notes for the sender):
(a) "The box and the printed documentation contain no source code and no written offer either,
and I found no source code release for this model on your website."
(b) "The documentation contains a written offer for the source code: [QUOTE IT]. I hereby accept
this offer."
(c) "Your website offers [WHAT IS OFFERED, WITH ITS LINK], which does not include the items
listed below."]
I therefore ask you to provide the complete corresponding source code, as these licences
require:

- **GPL-2.0, section 3**: distributing the program in object code or executable form requires
  accompanying it with the complete corresponding machine-readable source code, or with a written
  offer, valid for at least three years, to give it to any third party. Section 3 defines the
  complete source code as all the source code for all modules the program contains, plus any
  associated interface definition files, plus the scripts used to control compilation and
  installation of the executable.
- **GPL-3.0, section 6**: conveying object code requires conveying the Corresponding Source. For
  object code in a User Product, such as this consumer camera, the Corresponding Source must be
  accompanied by the Installation Information (section 6, last paragraphs).
- **LGPL-2.1, section 6**: a work that uses the library must be accompanied by the complete
  corresponding source code of the library, including any changes; if the library is linked into
  an executable, also by the work that uses the library as object code and/or source code, so that
  the user can modify the library and relink the executable.

## The software concerned

The components below were identified in the camera's firmware (version strings and module
information are listed in the appendix). For each, I ask for the complete corresponding source
code, including your modifications, the build configuration and the scripts or makefiles used to
build and install it, in the version that is installed on the camera:

1. **Linux kernel 5.10.130** (GPL-2.0) as built for the iPRO8500RV11AL SoC: the complete kernel
   source tree, including the vendor platform code for this chip (the "lotus" / "ratel" drivers:
   clock, reset, GPIO, DMA, I2C, SPI, UART, RTC, watchdog, timers, power management, the
   FMC100 flash controller, the SD host, the IOTG85 USB controller and its PHY), the kernel
   configuration file (`.config`) and the device tree source of this board.
2. **The Realtek RTL8188FU Wi-Fi driver** (GPL-2.0), built into the kernel (version string
   `v5.15.18-89-g1aab45291.20241127`), with its build configuration.
3. **All 29 kernel modules** on the data partition, which all declare `MODULE_LICENSE("GPL")`:
   the 27 `xm_*` media modules (`xm_osal`, `xm_common`, `xm_pm`, `xm_vgs`, `xm_region`,
   `xm_isp`, `xm_vpss`, `xm_vi`, `xm_chnl`, `xm_vedu`, `xm_rc`, `xm_jpege`, `xm_h264e`,
   `xm_venc`, `xm_vo`, `xm_fb`, `xm_cipher_drv`, `xm_otp`, `xm_acomm`, `xm_aio`, `xm_ao`,
   `xm_ai`, `xm_aenc`, `xm_adec`, `xm_npu`, `xm_dbi`, `xm_lsadc`, including the OSAL / media
   memory allocator in `xm_osal`), and the two board drivers **`motor.ko`** (stepper motors,
   IR-cut and IR LED) and **`gpio_driver.ko`** (`/dev/gpio`), with their makefiles.
4. **U-Boot 2020.01** (GPL-2.0-or-later) as installed in the boot partition, including the
   SD-card update function (`lsupdate`), the board configuration, and the U-Boot environment
   tools (`fw_printenv` / `fw_setenv`) shipped in the root filesystem.
5. **BusyBox 1.27.2** (GPL-2.0), as shipped in the root filesystem, with its configuration
   file (`.config`).
6. **wpa_supplicant 2.11** as shipped, which is statically linked with **wolfSSL 5.9.1**
   (GPL-3.0) and **libnl-tiny** (LGPL-2.1): the Corresponding Source of the whole binary under
   GPL-3.0 section 6 (wpa_supplicant with its build configuration, wolfSSL with its configure
   options, libnl-tiny), together with the Installation Information. If you distribute wolfSSL
   under a commercial licence from wolfSSL Inc. instead of the GPL, please tell me so.
7. **wireless_tools 29** (GPL-2.0): the `iwconfig` program in the root filesystem, and the
   wireless_tools library code (iwlib) that is linked into the camera application
   `swann_2505ac`.
8. **The camera application `swann_2505ac`**, as far as the licences of the components linked
   into it require:
   - **mongoose** (GPL-2.0, or a commercial licence from Cesanta): if it is used under the
     GPL-2.0, the source code that GPL-2.0 section 3 requires; if you hold a commercial
     licence, please tell me so;
   - **zbar** (LGPL-2.1), statically linked: its source code including any changes, and the
     material that LGPL-2.1 section 6(a) requires to relink the application with a modified
     zbar (the application's object files, or another way to relink it);
   - **wireless_tools / iwlib** (GPL-2.0), see item 7.
9. **The C runtime libraries** in the root filesystem and the application partition:
   **uClibc-ng 1.0.48** (LGPL-2.1: `libuClibc-1.0.48.so`, `ld-uClibc-1.0.48.so`), and
   **libgcc_s** and **libstdc++** from **GCC 12.2.0** (GPL-3.0 with the GCC Runtime Library
   Exception: `libgcc_s.so.1`, `libstdc++.so.6.0.30`): their source code with every change you
   made and the build configuration. If they are unmodified upstream releases, it is enough to
   confirm the exact upstream versions and the configuration used.
10. Any other software in the firmware that is licensed under the GPL or the LGPL and is not
    listed above, and the licence texts of all of it (I found none in the firmware).

## Delivery and costs

A download link or an archive sent by e-mail is the most convenient for me. A physical medium
sent to the address above is fine as well. I will pay the reasonable cost of physically
performing the source distribution, as GPL-2.0 section 3(b), GPL-3.0 section 6(b) and
LGPL-2.1 section 6(c) allow; please tell me the amount before you send a medium.

I would be grateful for an acknowledgement of this request and for the source code, or for a
date when it will be available, within 30 days. If another company or department is responsible,
please forward this letter and let me know.

Thank you in advance.

Yours faithfully,

[SIGNATURE]

[OWNER NAME]

---

## Appendix: identification of the firmware components

Read from the camera's own firmware image (identifiers only; no device-specific data):

| Component | Identification in the firmware |
|---|---|
| SoC | iPRO8500RV11AL ("ratelvxx"; device tree model "Lotus IPRO8500RVXX DEMO Board") |
| Linux kernel | banner `Linux version 5.10.130 ... (arm-gcc12.2.0-linux-uclibceabi-gcc 12.2.0, GNU ld 2.35) #1 PREEMPT Wed Apr 22 14:44:24 CST 2026`; module vermagic `5.10.130 preempt mod_unload ARMv7 thumb2 p2v8` |
| RTL8188FU driver | built in; version `v5.15.18-89-g1aab45291.20241127` |
| Kernel modules | 29 files in the data partition's `modules/` folder, all `license=GPL`; `xm_osal` and `xm_lsadc` name the vendor SDK tree `ipro85_linux-v1.5.8`, most media modules carry the build tags SPC022 / SPC023 |
| U-Boot | U-Boot 2020.01 (prompt `livingstyle#`), with the SD-card updater `lsupdate`; `fw_printenv` "Compiled with U-Boot 2020.01" |
| BusyBox | BusyBox 1.27.2 |
| wpa_supplicant | `wpa_supplicant v2.11`, statically linked with wolfSSL 5.9.1 (build options include `--enable-wpas`) and libnl-tiny |
| wireless_tools | `iwconfig`: "Wireless-Tools version 29" |
| Camera application | `swann_2505ac` (application version 2.3.76, inferred): mongoose, zbar and iwlib linked in |
| C runtime | uClibc-ng 1.0.48; libgcc_s and libstdc++ (GLIBCXX_3.4.30) from GCC 12.2.0 |

---

## Notes for the sender (remove before sending)

- Fill in the placeholders. The serial number and the purchase date identify your unit and show
  that you received the firmware as a customer. Do not add Wi-Fi details, passwords, MAC
  addresses or anything else read from the camera.
- The `[CONFIRM BEFORE SENDING]` block: only the firmware part was checked when this draft was
  written (its file systems hold no licence text and no written offer; STOCK_AUDIT.md). Before
  sending, look for a GPL notice, an "open source licences" leaflet or a written offer in the box,
  the quick-start guide and other printed papers, the Swann app (an "About" or "Open source
  licences" screen) and Swann's support and download pages for this model. Keep the sentence that
  matches what you found and delete the others: a statement in the letter that turns out to be
  wrong weakens it. A written offer (GPL-2.0 section 3(b)) is valid for three years and for any
  third party: if there is one, quote it and accept it, as in (b).
- Send it by e-mail if Swann publishes a legal or open-source address, otherwise by registered
  post. Keep a copy and the proof of sending. Look up the current addresses on swann.com (legal
  or privacy pages) and in the product documentation; this draft does not invent any.
- The manufacturer is named "Living Style" in the firmware (the U-Boot prompt and the RTSP server
  name). Copy them in if you can find a contact; Swann, as the seller, remains responsible.
- The 30 days are a polite deadline, not a legal one. If there is no answer, a reminder and then
  the Software Freedom Conservancy (GPL compliance) or the Free Software Foundation Europe can
  help.
- Background and the full component list with evidence: `STOCK_AUDIT.md` (keep that report
  private; this letter contains only public version identifiers).
