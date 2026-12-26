# gnos-ng Manual: Network Scenarios

**gnos-ng __VERSION__** · As of 17 Dec 2026 · for anyone who connects a station to a network or builds their own network

This manual answers one question: **What do I have to set so that my
station belongs to the network I mean?** It shows three scenarios, each with a
network diagram, a step-by-step guide, pictures from the program and the
explanation of **why** a setting is necessary.

| Scenario | Who are you? | What do you have to do? | Chapter |
|---|---|---|---|
| **1 Standard network** | You use the existing network around the central station **DL4QB / DB0SEP**. | Change nothing in the `gnos.ini`. For HAMNET: normally no key needed. | 2 |
| **2 Second master** | You run your own master that syncs with DL4QB / DB0SEP via HAMNET, and you have your own clients. | Master: switch on the mailbox. Clients: change four values. | 3 |
| **3 Own network** | You run an independent network without a connection to DL4QB / DB0SEP, with your own VHF/UHF and HAMNET users. | Master: server role and optional own HAMNET keys. Clients: four values plus HAMNET address. | 4 |

The examples use fictional callsigns: **DL6XYZ-2** and **DB0ABC-2** for
a foreign master, **DF1ABC-4**, **DL8AAA-4** for clients. Replace them with
your own.

---

## 1. Overview: Which scenario suits you?

### 1.1 The basic idea: master and clients

In a gnos network there is one station that provides services for all the others.
In this manual it is called the **master** (in the network of DL4QB / DB0SEP: the
**central station**). All other stations are **clients**. The master provides:

| Service of the master | What it is for |
|---|---|
| **Mail server** | accepts the clients' mail, holds it and delivers it |
| **Mailbox** (e.g. `DL4QB-10`) | shared message rubrics that every client syncs |
| **HAMNET server** (port 8093) | point of contact for stations that come via the data network |
| **Bridge VHF/UHF ↔ HAMNET** | passes broadcasts between radio and the data network |
| **MeshCom node** (optional) | fallback for short mail via the MeshCom network |

Every **client** remembers four values in its `gnos.ini` that point to *its*
master. The setup writes the defaults **DB0SEP-2**, **DL4QB-2**,
**DB0SEP-12** and **DL4QB-10** there. That suits everyone who belongs to the
network of DL4QB / DB0SEP. If your station belongs to a different master, these
four values must point to **its** callsigns. That is what chapters 3 and 4 are
about.

### 1.2 Decision aid

![Decision aid: Which scenario suits you?](images/N_05_entscheidung_en.png)

Answer two questions from top to bottom:

1. **Do you only want to use the existing network?** Then it is **scenario 1**. You
   do not need to rebuild anything.
2. **Should your own master sync with the central station (via HAMNET)?** If yes,
   it is **scenario 2**: The central station remains master, your master fetches the
   data there. If no, it is **scenario 3**: Your network works on its own.

### 1.3 The three routes between the stations

The drawings in this manual always use the same lines:

- **HAMNET** (solid, purple): the data network of radio amateurs. It works
  like a radio channel, but does not occupy a frequency. An existing, logged-in
  HAMNET connection is preferred by gnos **over** radio.
- **VHF/UHF radio** (dashed, green): Direwolf with AX.25. The range is
  **regional**: only stations that hear the master (and are heard by it) get
  through via VHF/UHF.
- **MeshCom** (dotted, orange): short messages via a MeshCom node.
  Mail goes over it only as a fallback.

> **Important:** The **mailbox sync** runs **only via VHF/UHF or HAMNET**,
> **never via MeshCom and never via HF (shortwave)**. Anyone who only has MeshCom
> gets mail, but no mailbox rubrics.

### 1.4 What you need for all scenarios

- **gnos-ng is installed** (setup manual for Linux or Windows).
- You can sign in to the **web interface** (`https://localhost:8780/`).
- You can open the file **`gnos.ini`** with a text editor. Where it is located and
  how you change it safely is described in Section 3.4.

---

## 2. Scenario 1: The standard network around DL4QB / DB0SEP

![Scenario 1: The standard network around DL4QB / DB0SEP](images/N_01_szenario1_standardnetz_en.png)

### 2.1 The picture

- The **central station** (blue) is the only master. It provides the mail server,
  the mailbox, the HAMNET server, the VHF/UHF bridge and a MeshCom node.
- **On the left**, stations are connected via **HAMNET**. A **HAMNET key** is
  normally not needed; the central station is open for valid callsigns. Only
  with the key requirement switched on does each station need its own key.
- **On the right** there are stations in the **VHF/UHF area** of the central
  station. They do not need a key.
- **Bottom right** there is a station that the central station cannot reach on
  VHF/UHF. For it only **MeshCom** remains: mail yes, mailbox sync no.

### 2.2 What you have to do

**You do not have to change anything in the `gnos.ini`.** The setup already enters
the central station as the mail server (`DB0SEP-2`, `DL4QB-2`, `DB0SEP-12`) and as
the target of the mailbox sync (`DL4QB-10`). Everything works on its own after the
setup. With HAMNET there is one extra step (accept the address; normally no key is needed).

### 2.3 Connecting via VHF/UHF

1. Set up gnos-ng with the setup and choose **VHF/UHF packet radio (AX.25)** for
   your radio.
2. Under **Station → Heard stations**, check whether **DL4QB-2** or **DL4QB-10**
   appears. The central station regularly sends a **beacon** (every 15 minutes);
   at the latest then it appears in the list.
3. If it never appears, you are **outside the VHF/UHF range**. Then only MeshCom
   helps for mail, or you use HAMNET.

**Why only regional?** VHF/UHF does not carry far. The central station stands in
one place; only stations that reach it can deliver mail via VHF/UHF and sync the
mailbox. The **mailbox sync** only starts once the central station has been heard in
the last 16 minutes.

### 2.4 Connecting via HAMNET

You need an **IP connection into HAMNET** (HAMNET VPN or direct access) that
**gnos cannot produce for you**. A personal **HAMNET key is normally not
needed**: the central station accepts every valid station without a key. Only if
the operator has switched on the key requirement (`require_key = yes`) do you
need a key from them.

**Why a key (only with key requirement)?** HAMNET is open, anyone on the network
could connect to the central station. With the key your station proves that it
belongs to the created callsign. The key itself **never goes over the network**;
gnos only sends a check code computed from it. Without the key requirement
(default) your station simply logs in with its callsign.

**Way A: during setup.** The setup asks for it (Linux in the terminal, Windows on
the page "Station"). You accept the defaults and only enter the key:

![Linux: question about the HAMNET port](images/S_08_linux_hamnet_abfrage.png)

- ① Answer **`y`** to set up a HAMNET port. Then the setup asks for the
  **Address** (`dl4qb.ikev2.hamnet.cloud` is the default) and the **Port**
  (`8093`). Accept both with **Enter**.

![Linux: HAMNET key](images/S_35_linux_hamnet_key.png)

- ① Normally just press **Enter** (the question is for an optional key; "empty =
  none"). Only with the key requirement switched on do you insert the **Key**
  here; it stays invisible on the screen. You can enter it later in the web
  interface (Way B).

![Windows: page Station with the group HAMNET](images/S_24_win_station.png)

- On **Windows** the group **HAMNET** is at the bottom of the page "Station":
  **Address** and **Port** stay, the **Key** field is normally left empty. Only
  with the key requirement switched on do you enter the key there. With
  **Test** the setup checks whether the central station answers and accepts the
  login - even without a key.

**Way B: later in the web interface.** Open **Station → Radio ports & Modem** and
look for the **HAMNET login** card:

![HAMNET login card](images/N_15_client_anmeldung_standard_en.png)

- ① **Target:** the central station with port.
- ② **Status:** The target is **"connected, logged in"**.
- ③ **Key set:** yes or no. Without a key the card shows the hint that it is
  optional.
- ④ **Key** field (normally empty), ⑤ **Save**, ⑥ **Remove key**.

After **Save** your station immediately logs in again. If it had no HAMNET port
before, the web interface creates one and requires a **restart of gnos**.

### 2.5 How you check whether everything works

1. The **HAMNET login** card shows **"connected, logged in"**.
2. The **Monitor** at the bottom reports `HAMNET: logged in at …`.
3. Under **Heard stations** **DL4QB-2** appears with the port **hamnet**.
4. Under **BBS** the status line names the target of the sync in brackets:
   `status: ready (DL4QB-10)`.

### 2.6 Which route for what

| Function | VHF/UHF | HAMNET | MeshCom | HF (shortwave) |
|---|---|---|---|---|
| **Mail** | yes | yes (takes priority over radio) | only as fallback (pickup notice) | yes |
| **Mailbox sync** | yes | yes | **no** | **no** (only connect manually) |

### 2.7 What happens in the background

1. Your mail goes to the entered mail server. With an existing HAMNET connection,
   gnos prefers **HAMNET over radio**.
2. The mailbox sync runs on schedule (daily at a fixed time or every two hours at
   a random minute) with the mailbox `DL4QB-10`.
3. The central station passes broadcasts via its **bridge** between VHF/UHF and
   HAMNET. That is why VHF/UHF stations and HAMNET stations reach each other.

---

## 3. Scenario 2: A second master fetches the data from the central station

![Scenario 2: A second master fetches the data from the central station](images/N_02_szenario2_aussenstelle_en.png)

### 3.1 The picture

- The **central station** remains the master of the network. Its own clients stay
  **unchanged** (box top right).
- **Master 2** (green) is a **client via HAMNET** for the central station: it
  logs in (normally without a key; only with key requirement with a key from
  DL4QB) and syncs its mailbox with `DL4QB-10`.
- Master 2 in turn serves **its own clients** on VHF/UHF. They hear it and often
  not the central station; for them Master 2 is the central station on site.
- The orange box on the right says what has to be changed on **every client of
  Master 2**. That is the core of this chapter (Section 3.4).

### 3.2 Setting up master 2

Master 2 works in the **standard setup as in scenario 1**: HAMNET port (a key is
normally not needed), mail server and sync target stay on the defaults
(`DB0SEP-2`, `DL4QB-10`). **One** change is added: it must switch on its own
mailbox.

![Master 2: switch on the mailbox in gnos.ini](images/N_23_master2_bbs_en.png)

- ① `[bbs]`, `enabled = yes`: **switches on the mailbox of the station.**

**Why?** In the setup it says `enabled = no`. Then the station does not accept any
calls on its mailbox. Only with `yes` does it listen on the callsign
**`DL6XYZ-10`** (your callsign without SSID plus `-10`). The field `callsign` stays
empty: gnos forms the callsign itself.

Afterwards:

1. **Set up rubrics:** Open **BBS → Sync rubrics** and enter the rubrics that your
   master should fetch from the central station (default: **Technik**). Only these
   rubrics run through the chain to your clients.
2. **Do not switch off the beacon.** Master 2 sends a beacon every 15 minutes
   (default of the setup). Only through this do its clients **hear** it, and only
   then do they start the mailbox sync.
3. **Check:** The status line under **BBS** names `(DL4QB-10)` in brackets, and
   **Sync now** fetches the rubrics.

### 3.3 Why the clients of master 2 must be changed

Every freshly set-up station enters the central station as the mail server and as
the sync target. But your VHF/UHF clients do **not** reach the central station:

- Their **mail** would go to `DB0SEP-2` / `DL4QB-2`. On VHF/UHF nobody answers
  there; the mail would stay in the queue and be given up after **72 hours**.
- Their **mailbox sync** tries `DL4QB-10`. There too no radio contact comes about,
  and the sync is skipped ("not heard").

If the four values instead point to **Master 2**, both go via VHF/UHF to it. It
passes the mail on to the central station via HAMNET and syncs the rubrics with it.

### 3.4 Changing the four values on the client

![Which value in gnos.ini points to what?](images/N_04_wert_zuordnung_en.png)

The four values are in two sections of the `gnos.ini` of the **client**:

| No. | Section, key | Default (setup) | New (example) | Meaning |
|---|---|---|---|---|
| 1 | `[smtp]` `mailforwarder` | `DB0SEP-2` | `DB0ABC-2` | Mail server, as it is called in the **MeshCom network**. All outgoing mail goes to it. |
| 2 | `[smtp]` `mailforwarder_hf` | `DL4QB-2` | `DL6XYZ-2` | Mail server, as it is called **on VHF/UHF/HF (shortwave)**. Empty = same as No. 1. |
| 3 | `[smtp]` <code style="white-space:nowrap">mailforwarder_node</code> | `DB0SEP-12` | `DB0ABC-12` | **MeshCom node** of the master. Empty = no MeshCom route. |
| 4 | `[bbs_sync]` `target` | `DL4QB-10` | `DL6XYZ-10` | **Mailbox** of the master for the sync. |

**If your master has only one callsign** (that is the normal case for a master
without MeshCom), you enter only **No. 1 and No. 4** and leave No. 2 and No. 3
**empty**:

![If your master has only one callsign: leave No. 2 and 3 empty](images/N_22_client_ein_rufzeichen_en.png)

- ① `mailforwarder = DL6XYZ-2`: your master.
- ② and ③: **leave empty**, do not fill in.
- ④ `target = DL6XYZ-10`: its mailbox.

> **Important: Do not leave the defaults, but overwrite or empty them.**
> If No. 2 still says `DL4QB-2`, the client tries the central station on VHF/UHF and
> not your master. That is the most common mistake.

#### Step by step

1. **Quit gnos:** In the web interface at the bottom left **Quit gnos** (not during
   a transmission). Otherwise gnos overwrites your change the next time a setting
   is saved.

2. **Open the file.** On **Linux** it is located at `~/.config/gnos-ng/gnos.ini`,
   for example in the terminal with `nano ~/.config/gnos-ng/gnos.ini`. On
   **Windows** it is located as `etc\gnos.ini` in the program folder of gnos-ng;
   open it with a right-click → **Open with → Notepad**.

3. **Find the section:** Search for `[smtp]` (Ctrl+W in `nano`, Ctrl+F in Notepad).

4. **Change the values** as in the table: after the `=` the new value, for "empty"
   **nothing**. Write each callsign in full, including the SSID, for example
   `DL6XYZ-2`. **SSID 7** is reserved for mail and never belongs in these entries.

5. **Second section:** Search for `[bbs_sync]` and change `target`.

6. **Save** and **start gnos again** (desktop icon `gnos-ng`).

This is how the change looks in the file (example with two callsigns):

![Before and after in the gnos.ini of the client](images/N_21_client_vorher_nachher_en.png)

- ① to ④ are the four values; the numbers correspond to the table above.

#### Check

![Mailbox page of the client with the target DL6XYZ-10](images/N_14_client_mailbox_en.png)

- ① The status line names the **target of the sync** in brackets:
  `status: ready (DL6XYZ-10)`. If it still says `DL4QB-10`, the client has not
  adopted the value.
- ② **Sync now** starts the sync immediately. It only works if your master was
  **heard** in the last 16 minutes (page **Heard stations**).

To check the mail you write a mail to another station. Under **Mail → Sent** the
**Delivery route** shows the way via your master.

### 3.5 How it runs in the background

![Scenario 2: How mailbox and mail run through the chain](images/N_06_szenario2_wege_en.png)

- **A, mailbox rubrics:** Someone writes in a rubric at the central station. Master 2
  fetches the message via HAMNET, the client fetches it from Master 2 via VHF/UHF.
  If the client writes itself, it runs in the opposite direction.
- **B, mail:** The client gives its mail to Master 2. Master 2 itself has the
  central station entered as its mail server and passes the mail on there; the
  central station delivers. Replies find the way back.

### 3.6 Limits in scenario 2

- **Schedule:** Each stage syncs on its own schedule. A message therefore takes a
  while through the chain.
- **New mail to a client behind Master 2:** The central station does not know its
  clients. A **reply** finds the way back via Master 2. A completely new mail only
  arrives if the client is active in the MeshCom network (pickup notice).
- **Rubrics:** Only rubrics that Master 2 has subscribed to reach its clients.

---

## 4. Scenario 3: Your own independent network

![Scenario 3: Your own independent network](images/N_03_szenario3_autark_en.png)

### 4.1 The picture

- **No HAMNET to the central station.** DL4QB / DB0SEP (grey) stays out.
- Your **master** is the only master of its network. It is itself the **mail
  server**, has the **mailbox**, the **HAMNET server** and the **VHF/UHF station
  with bridge**.
- **On the left** are your **HAMNET users**. A key is normally not needed (open
  server); only with the key requirement switched on does each need a **key from
  your master**.
- **On the right** are your **VHF/UHF clients** within range of your master.
- You **create the keys yourself** for the key requirement (orange box top
  right).

### 4.2 Setting up the master

The master is set up like any station with the setup (VHF/UHF, optionally MeshCom).
For **HAMNET** you answer the question about the HAMNET port with **`n`** on Linux;
on Windows you leave **Address** and **Key** as they are and change that section
right afterwards. Then you change the `gnos.ini`:

![Master (scenario 3): change these places in gnos.ini](images/N_24_master3_ini_en.png)

| No. | Section, key | Value | Why |
|---|---|---|---|
| 1 | `[smtp]` `mailforwarder`, `mailforwarder_hf`, `mailforwarder_node` | **empty** | Your master is **itself** the mail server. If `DB0SEP-2` still stands there, it sends all mail to the central station, does not reach it, and the mail gets stuck. |
| 2 | `[bbs_sync]` `target` | **empty** | Your master is itself the **server** of the rubrics. With a target it would behave like a client (no deletion note for its clients) and would call `DL4QB-10` in vain. |
| 3 | `[bbs]` `enabled` | `yes` | switches on the **mailbox** `DL6XYZ-10` (as in scenario 2). |
| 4 | `[ports]` `active` | e.g. `vhf, hamnet` | switches on the **HAMNET server port** in addition to your VHF/UHF port. `vhf` is **your** existing VHF/UHF port; append `hamnet`. |
| 5 | `[port:hamnet]` | `modem = hamnet-server`, `host = 0.0.0.0`, `kiss_port = 8093`, `allow =`, `secrets =`, `require_key = no` | turns the port into the **HAMNET server**: `0.0.0.0` = listen on all addresses, `8093` = port, gnos fills `allow` and `secrets` as needed. `require_key = no` (default) accepts every valid callsign without a key; with `yes` the old access and key requirement applies again. |
| 6 | `[web]` `hamnet_keys` | `yes` | enables the **key management** (Section 4.3). |

If the setup has already created a section `[port:hamnet]` (Windows always, Linux
after `y`), **you change it** and do not create a second one: `modem` to
`hamnet-server`, `host` to `0.0.0.0`, and you delete the line `secret` (without s).

Afterwards:

1. **Firewall:** Allow **incoming** **TCP port 8093**.
2. **Restart gnos.**
3. **Check:** Under **Radio ports & Modem** the port `hamnet` appears with the modem
   **hamnet-server**, connections **0 / 16**.
4. **Do not switch off the beacon** (every 15 minutes, default) so that your
   VHF/UHF clients hear the master.

> **Security note:** The HAMNET protocol is, like amateur radio, **unencrypted**.
> Without the key requirement every valid callsign can log in; with
> `require_key = yes` the key protects the login. Therefore operate the port in
> **HAMNET or in a VPN**, not open on the Internet.

### 4.3 Creating your own keys (hidden in the user version)

**Why is it hidden?** Key management is intended for the central station only.
Therefore the card is missing in the version for normal users: the setup creates
neither the server port nor the switch `hamnet_keys`, and the example files do
not contain it either. Without the key requirement you do not need the card; only
if you set `require_key = yes` do you issue keys here. The **HAMNET access** card
only appears when **both** are there:

- a port with `modem = hamnet-server` (No. 4 and 5 above) **and**
- the switch `[web] hamnet_keys = yes` (No. 6 above).

If the switch is missing, you see **no** HAMNET card at all with a server port.
With the switch and the server port the master sees the **HAMNET access** card
instead of the "HAMNET login" card.

**How you issue a key:**

![HAMNET access card on the master](images/N_11_server_zugaenge_en.png)

- ① Card **HAMNET access** under **Station → Radio ports & Modem**.
- ② The list: callsign, whether a **key** is set, whether the station is currently
  **online** (with its address). On the right **New key** and **Remove**.
- ③ **online** = the station is currently logged in.
- ④ Field **Callsign** (base callsign without SSID, e.g. `DL8CCC`).
- ⑤ **Add access**.

After **Add access** gnos shows the key **a single time**:

![The new key, only visible now](images/N_12_server_schluessel_en.png)

- ① The **key** for the created callsign.
- ② **Copy** puts it in the clipboard.
- ③ The note: The key is shown **only now**. Pass it on to the station; it enters
  it in the web interface or during the setup.

Important about this:

- You only create the **base callsign**. It applies to **all SSIDs** (`DL8CCC-1`,
  `DL8CCC-4`, …).
- Pass the key **only to the holder of the callsign**, not via broadcast.
- **New key** immediately invalidates the old one and disconnects the station.
  **Remove** takes away its access.
- The keys are in your `gnos.ini` (file permissions 600). Never pass the file on
  and do not put it in an archive that others can see.
- **Without web interface** (Linux): `python3 -m gnos_ng.hamnet newkey` creates a
  key. You enter it yourself in `[port:hamnet]`: the callsign at `allow`,
  `Callsign:Key` at `secrets`, several separated by commas.

### 4.4 Setting up the clients

All clients of your network need the **four values** from Section 3.4, with the
callsigns of **your** master. This applies to VHF/UHF and HAMNET clients.

**VHF/UHF clients:** They only change the four values (Section 3.4). They need no
key.

**HAMNET clients:** They additionally change the target (and only with key
requirement the key) of the HAMNET port. This works already in the **setup**: On
Linux you enter the address **of your master** at **Address of the central
station** (instead of `dl4qb.ikev2.hamnet.cloud`), on Windows in the field
**Address**. You enter a key only with the key requirement switched on in the
field **Key**. `--hamnet-host`, `--hamnet-port` and `--hamnet-key` also exist for
`setup.sh`.

This is how it stands afterwards in the `gnos.ini` of the client:

![HAMNET section of a client in the own network](images/N_25_client_hamnet_ziel_en.png)

- ① `host`: the **address of your master** (name or IP in HAMNET).
- ② `secret`: the **key** that your master created for this callsign - only
  needed if your master has set `require_key = yes`.

Later you can change the key in the web interface (**HAMNET login** card); you
change the **Target** under **Settings → Station setup**.

#### Check on the client

![HAMNET login of a client with the address of the own master](images/N_13_client_anmeldung_en.png)

- ① **Target:** the address **of your master**, not DL4QB.
- ② **Status:** **"connected, logged in"**.
- ③ **Key set:** yes (only with key requirement) or no (normal).

Also check the **Mailbox page** (`status: ready (DL6XYZ-10)`, see Section 3.4).

### 4.5 Limits in scenario 3

- **VHF/UHF central control and broadcast deletion** are functions of the central
  station DL4QB / DB0SEP. Your master does not have them; it does not need them
  either.
- **Updates** gnos fetches over the Internet. Without Internet access the update
  display stays empty; you then install new packages by hand.
- **Reachability:** Your HAMNET users must be able to reach the address of your
  master by IP, and your master must be able to hear VHF/UHF clients.

---

## 5. If something does not work

| You see … | That means … | You do this |
|---|---|---|
| HAMNET card: **refused**, `authentication failed` | The master has switched on the key requirement; the key is wrong or has been renewed. | Ask the operator of the master for the current key. |
| HAMNET card: **refused**, `not on the allow list` | The master has switched on the key requirement; your callsign is not enabled. | Ask the operator to create your callsign (Section 4.3). |
| HAMNET card: **refused** with "Rufzeichen temporaer gesperrt" | Your callsign is blocked on the master. | contact dl4qb@darc.de. |
| HAMNET card: **disconnected** | The master is not reachable. | Check address and port, check the HAMNET VPN, open port 8093 in the firewall at the master. |
| Mailbox status line shows `DL4QB-10`, but you belong to Master 2 | `bbs_sync target` was not changed or gnos was running during the change. | Section 3.4: quit gnos, change `[bbs_sync] target`, start. |
| Mailbox sync: **not in MHeard** / "Sync skipped" | The master was not heard in the last 16 minutes. | Check whether the master sends a **beacon**; look at **Heard stations**. |
| Mail stays in **Mail → Queue** ("waiting") | The mail server is not reachable, or `mailforwarder_hf` still says `DL4QB-2`. | Check the four values (Section 3.4), especially No. 2 and 3. |
| On the master the **HAMNET access** card is missing | `hamnet_keys = yes` or the port `hamnet-server` is missing. | Section 4.3: check both, restart gnos. |
| On the master the port only shows **hamnet**, not **hamnet-server** | `modem = hamnet-server` was not entered. | Change `[port:hamnet]` (Section 4.2). |

---

## 6. Glossary

- **master:** station that provides the mail server, mailbox and HAMNET server for
  others. In the network of DL4QB / DB0SEP it is called **central station**.
- **client:** normal station that hangs on a master.
- **Mail server / mail forwarder:** the station to which a client gives **all**
  outgoing mail (setting `mailforwarder`). It delivers.
- **Mailbox:** the shared packet mailbox of the master (e.g. `DL4QB-10`) with
  rubrics. The **mail inbox**, in contrast, is your personal mail.
- **Mailbox sync:** gnos syncs the subscribed rubrics with the mailbox of the
  master, in both directions.
- **HAMNET:** fast data network of radio amateurs on TCP/IP.
- **HAMNET key:** optional password for a callsign; normally not needed, only
  with the key requirement of the HAMNET server.
- **Beacon:** regular transmission of a station; through it, it is **heard** by
  others.
- **Bridge:** function of the master that passes broadcasts between VHF/UHF and
  HAMNET.
- **MeshCom:** LoRa network with Internet connection; in gnos for short messages.
- **`gnos.ini`:** the configuration file of your station.
