<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img alt="GNOS-NG — Next-Generation Amateur Radio Data &amp; Cross-Communication Hub" src="assets/banner-light.svg" width="100%">
</picture>

<br>

**English** · [Deutsch](README.de.md)

<br>

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/Platform-Linux%20%7C%20Raspberry%20Pi%20%7C%20Windows-0284C7?style=flat-square)](#quick-start--2-minute-install)
[![Cross-Hub](https://img.shields.io/badge/Cross--Hub-VHF%20%E2%86%94%20HF%20%E2%86%94%20HAMNET%20%E2%86%94%20MeshCom-10B981?style=flat-square)](#why-gnos-ng--a-new-generation-of-amateur-data-communication)
[![Latest Release](https://img.shields.io/badge/Download-Latest%20Release-F59E0B?style=flat-square&logo=github)](https://github.com/DL4QB/gnos-ng/releases)
[![License](https://img.shields.io/badge/License-GPL--2.0--or--later-6366F1?style=flat-square)](LICENSE)

<h3>
  A new generation of decentralized amateur radio data communication —<br>
  one multifunctional messaging hub bridging VHF, HF, MeshCom &amp; HAMNET.
</h3>

<p>
  <a href="https://github.com/DL4QB/gnos-ng/releases"><b>⬇ Download Latest Release</b></a> ·
  <a href="#-why-gnos-ng--a-new-generation-of-amateur-data-communication">Why GNOS-NG?</a> ·
  <a href="#-inside-the-control-room--sidebar-tour">UI Tour</a> ·
  <a href="#-quick-start--2-minute-install">Install in 2 Minutes</a>
</p>

<p>
  📘 <b>Setup manuals (PDF, beginner-friendly, illustrated; written in German):</b>
  <a href="SETUP-MANUAL-LINUX.pdf">Linux / Raspberry Pi</a> ·
  <a href="SETUP-MANUAL-WINDOWS.pdf">Windows</a>
</p>

</div>

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/01-hud-control-room.png" alt="GNOS-NG Control Room HUD" width="100%"><br>
      <sub><b>Control Room (HUD)</b> — Live status lamp, 1 h activity rings across HF/VHF/MeshCom, 24 h traffic &amp; packet monitor</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/02b-mesh-topology.png" alt="GNOS-NG Hybrid Mesh Routing Topology" width="100%"><br>
      <sub><b>Hybrid Mesh Routing (Sidebar: Mesh routing)</b> — Self-organizing topology bridging VHF &amp; HAMNET across multiple hops</sub>
    </td>
  </tr>
</table>

> **🔑 HAMNET Access:** Want to connect via **HAMNET** to the central station? You need a personal activation key — request yours by e-mail to **[dl4qb@darc.de](mailto:dl4qb@darc.de)** and make sure to include your **callsign**.

---

## ⚡ Why GNOS-NG? — A New Generation of Amateur Data Communication

Classic Packet Radio proved that amateurs could build independent digital networks — yet most tools remained stuck in isolated single-band silos, static paths, and 80×25 text terminals.

**GNOS-NG takes the spirit of KA9Q NOS / Packet Radio and evolves it into a modern, multifunctional communications hub.** Instead of running separate programs for VHF, shortwave, LoRa MeshCom, BBS bulletins, and file exchange, GNOS-NG unites **every digital amateur path** inside one sleek, zero-cloud platform with **true cross-communication**:

<table>
  <tr>
    <td width="33%" valign="top">
      <h4>🔀 True Cross-Communication</h4>
      <p>Messages, bulletins, and routes move seamlessly <b>across VHF/UHF, HF Shortwave, HAMNET, and MeshCom</b>. A 2m portable station can reach a peer over HAMNET, while MeshCom LoRa handhelds get instant mail-pickup alerts.</p>
    </td>
    <td width="33%" valign="top">
      <h4>🕸️ Self-Organizing Mesh</h4>
      <p>Stations discover neighbors automatically via <code>HELLO</code> beacons and compute multi-hop paths on demand with <b>Hybrid RIP + DSR Routing</b> — including end-to-end delivery receipts and automatic detouring when a relay drops.</p>
    </td>
    <td width="33%" valign="top">
      <h4>📡 Local-First &amp; Ready Anywhere</h4>
      <p>Everything stays locally on your Raspberry Pi, Linux box, or Windows laptop in SQLite — <b>no cloud, no internet required</b>. Control your entire station from a desktop browser, smartphone on Wi-Fi, or SSH terminal.</p>
    </td>
  </tr>
</table>

| Legacy Single-Mode Setup | **GNOS-NG Communications Hub** |
|---|---|
| Separate apps for Direwolf/VHF, HF modems, MeshCom & BBS | **One unified hub** bridging VHF FX.25, HF Mercury/VARA-ARQ, HAMNET & MeshCom |
| Manual digipeater chains & blind forwarding | **Automatic Hybrid Mesh Routing** (RIP `HELLO` + on-demand DSR route discovery) |
| Fire-and-forget messages | **End-to-end delivery receipts** & path tracing directly in your Mail folder |
| Plain ASCII text only | **Media Board (`IMGSYNC`)** with compressed **AVIF/WebP photos** & **Codec2 voice memos** |
| Hand-editing serial ports, audio cards & PTT | **Plug-and-play hardware detection** for Icom/Yaesu rigs, USB codecs & multi-rig profiles |
| Terminal-only operation | **Dark Control Room (HUD)**, Light Station Console, Mobile Web UI & Split-Screen TUI |

### How Cross-Communication Works in Practice

- **Field Day & SOTA Portability:** Plug a Raspberry Pi or Windows laptop into your transceiver via USB. GNOS-NG auto-detects your rig and sound card, runs **2400 Bd QPSK + FX.25** on VHF or **Mercury VARA-ARQ** on HF, and turns your tablet or phone into a wireless shack console.
- **Off-Grid Emergency Communications (EmComm):** When the internet and cell towers go dark, every station remains autonomous. Post an **`EMERGENCY-URGENT`** situation map or a **FreeDV / Codec2 voice memo** to the Media Board — compact previews sync first, urgent traffic takes priority, and multi-hop mesh routing automatically bypasses failed stations.
- **Seamless Gateway Bridging:** Dual-port stations running VHF AX.25 alongside HAMNET automatically advertise neighbors across both media. Field stations on 2 meters exchange mail, BBS rubrics, and media with HAMNET nodes transparently — while MeshCom LoRa nodes stay notified in real time.

---

## 📸 Inside the Control Room — Sidebar Tour

> Every screenshot below comes directly from a live running **GNOS-NG** instance with realistic sample traffic — showing the breadth of the left-hand sidebar menu.

### 1. Hybrid Mesh Routing — Neighbors, Quality & Multi-Medium Failover

GNOS-NG continuously measures bidirectional link quality (`RX quality` / `Their quality`) across **VHF** and **HAMNET**. When a station is reachable over both media, GNOS-NG keeps the faster route active and retains the RF path as an automatic backup — plus on-demand **DSR Route Search** for multi-hop targets.

<p align="center">
  <img src="assets/screenshots/02-mesh-routing.png" alt="GNOS-NG Mesh Routing Neighbors and Multi-Medium Routing Table" width="100%">
</p>

---

### 2. Mail with End-to-End Receipts & Attachments

Compose mail offline with attachments and distribution lists. GNOS-NG selects the smartest path automatically (`Direct` → `Multi-Hop Mesh` → `BBS Forwarder` → `MeshCom Notice`). In your **Sent** list, a **green checkmark badge** confirms the recipient received your mail across multiple hops, while an amber badge shows intermediate handoff.

<p align="center">
  <img src="assets/screenshots/03-mail-receipts.png" alt="GNOS-NG Mail with Multi-Hop Delivery Receipts and Attachment" width="100%">
</p>

---

### 3. MeshCom LoRa Integration & Priority Broadcasts

Keep **MeshCom** live streams, group channels (`262`, etc.), and direct messages right next to RF operations — and send priority-pinned **Broadcasts & Beacons** with digipeater confirmation (`✓`) and automatic cross-station synchronization (`↺`).

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/08-meshcom.png" alt="GNOS-NG MeshCom Live and Group Channels" width="100%"><br>
      <sub><b>MeshCom</b> — Live LoRa stream, group tabs, DMs &amp; cross-gateway alerts</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/10-broadcasts.png" alt="GNOS-NG Broadcast and Beacon" width="100%"><br>
      <sub><b>Broadcast &amp; Beacon</b> — Pinned priority alerts, filters &amp; digipeater confirmation</sub>
    </td>
  </tr>
</table>

> **🔑 HAMNET Access:** Want to connect via **HAMNET** to the central station? You need a personal activation key — request yours by e-mail to **[dl4qb@darc.de](mailto:dl4qb@darc.de)** and make sure to include your **callsign**.

---

### 4. Decentralized Media Board (`IMGSYNC`) & Light Station Console

Share photos directly from your camera or file picker, or record short **FreeDV / Codec2** voice messages in the browser — compressed to tiny **AVIF/WebP** payloads for narrow-band VHF/HAMNET links. Prefer a bright workspace? Switch anytime to the **Light Station Console** for live Radio Chat, Convers rooms, and file transfers.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/04-media-board.png" alt="GNOS-NG Decentralized Media Board" width="100%"><br>
      <sub><b>Media Board (IMGSYNC)</b> — Compressed photos, EMERGENCY-URGENT flag &amp; Codec2 voice</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/05-radio-chat-light.png" alt="GNOS-NG Light Station Console Radio Chat" width="100%"><br>
      <sub><b>Radio Chat (Light Mode)</b> — Direct QSOs, SHA-256 file transfer, Convers &amp; live monitor</sub>
    </td>
  </tr>
</table>

> **🔑 HAMNET Access:** Want to connect via **HAMNET** to the central station? You need a personal activation key — request yours by e-mail to **[dl4qb@darc.de](mailto:dl4qb@darc.de)** and make sure to include your **callsign**.

---

### 5. Radio Ports, Heard Stations (MHeard) & Multi-Rig Profiles

Manage **VHF Direwolf**, **HF Mercury**, and **HAMNET** ports at a glance, inspect every station heard across all bands in **Heard Stations**, and switch between multiple transceivers (**My Radios** — e.g. `IC-9700` base, `IC-7100` portable, `IC-705` SOTA pack) with automatic trial verification.

<table>
  <tr>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/11-ports-hamnet.png" alt="GNOS-NG Radio Ports and Modem" width="100%"><br>
      <sub><b>Radio Ports &amp; Modem</b> — VHF, HF &amp; HAMNET status</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/12-mheard.png" alt="GNOS-NG Heard Stations MHeard" width="100%"><br>
      <sub><b>Heard Stations</b> — Unified MHeard across all paths</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/13-my-radios.png" alt="GNOS-NG My Radios Multi-Rig Switcher" width="100%"><br>
      <sub><b>My Radios</b> — 1-click rig profiles with safety rollback</sub>
    </td>
  </tr>
</table>

> **🔑 HAMNET Access:** Want to connect via **HAMNET** to the central station? You need a personal activation key — request yours by e-mail to **[dl4qb@darc.de](mailto:dl4qb@darc.de)** and make sure to include your **callsign**.

---

### 6. Mobile Web UI & Split-Screen Terminal UI (TUI)

Carry the Control Room in your pocket over local Wi-Fi, or connect via SSH/console to the classic split-screen **Textual / curses** terminal interface with command prompt, multi-window tabs, and color-coded live monitor.

<table>
  <tr>
    <td width="32%" align="center" valign="top">
      <img src="assets/screenshots/06-mobile-hud.png" alt="GNOS-NG Mobile Responsive Control Room" width="100%"><br>
      <sub><b>Mobile Web UI</b> — Built for phones &amp; tablets</sub>
    </td>
    <td width="68%" align="center" valign="top">
      <img src="assets/screenshots/07-tui-terminal.png" alt="GNOS-NG Split-Screen Terminal UI" width="100%"><br>
      <sub><b>Terminal UI (Textual / curses)</b> — Fast keyboard workflow over SSH or console</sub>
    </td>
  </tr>
</table>

> **🔑 HAMNET Access:** Want to connect via **HAMNET** to the central station? You need a personal activation key — request yours by e-mail to **[dl4qb@darc.de](mailto:dl4qb@darc.de)** and make sure to include your **callsign**.

---

## 🌐 Architecture & Cross-Communication Flow

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/network-architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/diagrams/network-architecture-light.svg">
  <img alt="GNOS-NG Multi-Transport and Hybrid Mesh Architecture" src="assets/diagrams/network-architecture-light.svg" width="100%">
</picture>

</div>

### Smart Mail Delivery & Fallback Logic

```mermaid
flowchart LR
    A["Outgoing Mail<br/>(SQLite Outbox)"] --> B{"Direct Peer<br/>Heard / HAMNET?"}
    B -- Yes --> C["Direct SMTP-Lite<br/>(HAMNET / VHF / HF)"]
    B -- No --> D{"Hybrid Mesh Route<br/>(RIP / DSR)?"}
    D -- Yes --> E["Forward via First Hop<br/>(+ DSR Route Discovery)"]
    D -- No --> F{"Mail Forwarder /<br/>BBS Configured?"}
    F -- Yes --> G["Relay via BBS<br/>(Store & Forward)"]
    F -- No --> H["MeshCom Pickup Notice<br/>(if reachable)"]
    C --> I["✓ Delivery Receipt"]
    E --> I
    G --> I
```

<details>
<summary><b>Click to inspect the complete list of implemented capabilities</b></summary>

- **Cross-Transport Core:**
  - **VHF / UHF (`direwolf`):** AX.25 Layer-2 + **FX.25** forward error correction (`2400 Bd` QPSK default, `1200 Bd` AFSK optional), dynamic VHF channel fairness scheduler.
  - **HF Shortwave (`mercury`):** **VARA-compatible ARQ** (Control `8300` / Data `8301` with SNR telemetry) and **Broadcast KISS/TCP** (`8100`), plus `modem = auto` switching via `rigctld`.
  - **HAMNET:** Authenticated KISS/TCP tunnel bridging RF stations and IP-connected stations across medium boundaries.
  - **MeshCom:** Connects to your local LoRa MeshCom node (`EXTUDP`, port `1799`) for DMs, group channels, live stream sync, and automated mail pickup notices.
- **Messaging, BBS, Media & Conferencing:**
  - **Personal Mail & Internet Gateway:** Local SQLite inbox/sent/queue/blocked, 50 KB Base85 attachments, address book & distribution lists, mail review/monitoring, multi-hop mesh receipts, optional Internet e-mail gateway (`mi:`).
  - **Packet BBS:** Bulletin boards, OpenBCM-compatible Store & Forward (`bbs_fwd.ini`), subscribed rubrics sync, `MYBBS`, and built-in **7PLUS** encoder/download manager.
  - **Media Board (`IMGSYNC`):** Browser-side AVIF/WebP image compression, camera capture, FreeDV/Codec2 voice recording, `EMERGENCY-URGENT` priority, SHA-256 deduplication, and two-stage sync over HAMNET & VHF/UHF.
  - **Broadcasts, Convers & Files:** Pinned broadcasts, digipeater confirmation, `#gnos` Convers rooms + RF `INVITE`/`ACCEPT`, local Telnet gateway, and reliable SHA-256 chunked file transfer (`FILE/FDATA/FEND/FACK`; legacy TCP/IP FTP intentionally omitted).
- **Hardware Auto-Detection & Self-Protection:**
  - **Plug & Play Radios:** Probes Icom CI-V (`IC-7100`, `IC-7300`, `IC-7610`, `IC-705`, `IC-9700`), Yaesu (`FT-991 / FT-991A`), USB audio codecs, and any Hamlib rig (`rigctl -l`), plus shared `rigctld`.
  - **Signed Self-Update & Backups:** Web-based updates verified via **RSA-3072 PKCS#1 v1.5 + SHA-256** (`gnos_ng/updater/release_key.py`), TX-safe restart guard (`txguard`), 3-attempt automatic rollback watchdog, and one-click backup/restore.

</details>

---

## 🚀 Quick Start — 2-Minute Install

Get your station on the air with pre-built packages from **[GitHub Releases](https://github.com/DL4QB/gnos-ng/releases)** — everything you need is either bundled or installed automatically by the setup wizard.

| Platform | Requirements | What Setup Provides |
|---|---|---|
| **Windows** | Windows 10 or 11 (64-bit), optional USB transceiver | **All-in-One Portable ZIP** with embedded Python, Textual, **Mercury**, and **Direwolf** — zero system install |
| **Linux / Raspberry Pi** | Debian 13 (Trixie) or Raspberry Pi OS (`arm64` / `amd64`), Python **3.9+** | Guided `./setup.sh` installs Mercury (HERMES `apt`), `rigctld`, `systemd` service & `Textual` UI |

### Windows (Portable All-in-One — Zero Dependencies)

1. Download **`gnos-ng-windows-portable-<version>.zip`** from **[GitHub Releases](https://github.com/DL4QB/gnos-ng/releases)**.
2. Extract the full ZIP into a dedicated folder (e.g. `C:\gnos-ng`) — **never launch from inside the ZIP preview**.
3. Run **`Setup.exe`** (click *"More info → Run anyway"* if SmartScreen appears).
4. Pick your mode (Radio, MeshCom-only, or HAMNET), callsign, and sound card/PTT in the graphical wizard.
5. Launch **`gnos-ng.exe`** — your browser opens directly to the Web UI (initial password: `admin`, changed immediately on first login).

> Windows guides: [`windows/SETUP.md`](windows/SETUP.md) · [`windows/README-WINDOWS.md`](windows/README-WINDOWS.md) · [`windows/portable/README.md`](windows/portable/README.md)

### Linux / Raspberry Pi (Guided Setup)

```bash
# Download & extract gnos-ng-install-<version>.tar.gz from GitHub Releases, then:
./setup.sh --check-only   # optional: check prerequisites only
./setup.sh                # interactive setup (Radio, MeshCom-only, or HAMNET-only)
./start.sh                # launch GNOS-NG
```

### First Login & Illustrated Setup Handbooks (PDF)

- **Browser Access:** Open `https://localhost:8780/` (or your station's LAN IP), accept the local self-signed TLS certificate once, sign in with `admin`, and set your own password.
- **Step-by-Step Beginner Handbooks:** Illustrated PDF manuals for Linux and Windows (written in German): [`SETUP-MANUAL-LINUX.pdf`](SETUP-MANUAL-LINUX.pdf) and [`SETUP-MANUAL-WINDOWS.pdf`](SETUP-MANUAL-WINDOWS.pdf) in the repository root; the editable sources are in [`setup-manual/`](setup-manual/). The same PDFs are attached to each **[GitHub Release](https://github.com/DL4QB/gnos-ng/releases)**.
- **Config Examples & Service Files:** [`examples/`](examples/) · [`etc/systemd/`](etc/systemd/).

---

## 🔒 Security, Updates & Local Reliability

- **RSA-3072 Verified Self-Updates:** Every Web UI update checks `SHA256SUMS.sig` against the built-in public key (`gnos_ng/updater/release_key.py`) using **RSA-3072 PKCS#1 v1.5 + SHA-256** before unpacking.
- **TX-Safe Restarts:** Updates and rig switches automatically wait for active RF transmissions to finish (`txguard`).
- **3-Attempt Automatic Rollback:** If a new version fails to start cleanly, the watchdog restores your previous installation and config automatically.
- **One-Click Station Backup:** Export and restore full station snapshots (settings, SQLite mail/BBS, keys) anytime under **Settings → Backup**.

---

## 💬 Support, Contributing & License

- **Questions, Feedback & Bugs:** Open an issue in **[GitHub Issues](https://github.com/DL4QB/gnos-ng/issues)** with your OS, version (`CHANGELOG.md`), and anonymized logs (never upload `gnos.ini`, HAMNET keys, or passwords).
- **Changelog & Release Notes:** [`RELEASE-NOTES.md`](RELEASE-NOTES.md) · [`CHANGELOG.md`](CHANGELOG.md)
- **Contact:** **DL4QB** (`dl4qb@darc.de`)
- **License:** **GPL-2.0-or-later** — see [`LICENSE`](LICENSE) and [`pyproject.toml`](pyproject.toml). Third-party binaries such as Mercury under `vendor/mercury/` remain subject to their own licenses.

---

<div align="center">
  <sub>Built for next-generation, resilient amateur radio data communication · 73 de DL4QB</sub>
</div>
