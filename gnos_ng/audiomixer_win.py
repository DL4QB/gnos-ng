"""Windows-Endpunkt-Lautstaerke (RX = Capture, TX = Render).

Nutzt PowerShell mit eingebettetem C# (COM-Interop ``IMMDeviceEnumerator``/
``IAudioEndpointVolume``).  Das PowerShell-Skript ist eine Konstante; Parameter
werden **nur** ueber Umgebungsvariablen uebergeben (kein String-Einbau von
Benutzereingaben).  Ausgabe ist JSON auf ``stdout``.

Der Klammerinhalt des Geraetenamens ("USB Audio Device") identifiziert die
Karte; derselbe Klammerinhalt verknuepft den Capture-Namen ("Mikrofon (USB
Audio Device)") mit dem Render-Namen ("Lautsprecher (USB Audio Device)").
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from typing import Optional

# Klammerinhalt des Geraetenamens: nur sichere Zeichen (vor der Uebergabe).
_PAREN_RE = re.compile(r"^[\w .()\-+/]{1,80}$")

_TIMEOUT = 15

# PowerShell-Skript: eingebettetes C# fuer den COM-Zugriff.  Parameter kommen
# aus GNOS_PAREN/GNOS_ACTION/GNOS_WHICH/GNOS_PERCENT, niemals aus dem Skript.
_PS_SCRIPT = r'''
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$ErrorActionPreference = 'SilentlyContinue'
$paren = [string]$env:GNOS_PAREN
$action = [string]$env:GNOS_ACTION
$which = [string]$env:GNOS_WHICH
$percentText = [string]$env:GNOS_PERCENT

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public class GnosAudio
{
    const int RENDER = 0;
    const int CAPTURE = 1;
    const int DEVICE_STATE_ACTIVE = 0x00000001;
    const int CLSCTX_INPROC_SERVER = 1;

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    class MMDeviceEnumeratorComObject { }

    [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceEnumerator
    {
        int EnumAudioEndpoints(int dataFlow, int stateMask, out IMMDeviceCollection devices);
    }

    [Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDeviceCollection
    {
        int GetCount(out int count);
        int Item(int index, out IMMDevice device);
    }

    [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IMMDevice
    {
        int Activate(ref Guid iid, int clsCtx, IntPtr activationParams, [MarshalAs(UnmanagedType.IUnknown)] out object interfacePointer);
        int OpenPropertyStore(int storageAccess, out IPropertyStore properties);
        int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
        int GetState(out int state);
    }

    [Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IPropertyStore
    {
        int GetCount(out int count);
        int GetAt(int index, out PropertyKey key);
        int GetValue(ref PropertyKey key, out PropVariant value);
        int SetValue(ref PropertyKey key, ref PropVariant value);
        int Commit();
    }

    [Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IAudioEndpointVolume
    {
        int RegisterControlChangeNotify(IntPtr notify);
        int UnregisterControlChangeNotify(IntPtr notify);
        int GetChannelCount(out int count);
        int SetMasterVolumeLevel(float level, ref Guid ctx);
        int SetMasterVolumeLevelScalar(float level, ref Guid ctx);
        int GetMasterVolumeLevel(out float level);
        int GetMasterVolumeLevelScalar(out float level);
        int SetChannelVolumeLevel(uint channel, float level, ref Guid ctx);
        int SetChannelVolumeLevelScalar(uint channel, float level, ref Guid ctx);
        int GetChannelVolumeLevel(uint channel, out float level);
        int GetChannelVolumeLevelScalar(uint channel, out float level);
        int SetMute(bool mute, ref Guid ctx);
        int GetMute(out bool mute);
        int GetVolumeStepInfo(out uint step, out uint count);
        int VolumeStepUp(ref Guid ctx);
        int VolumeStepDown(ref Guid ctx);
        int QueryHardwareSupport(out uint support);
        int GetVolumeRange(out float min, out float max, out float inc);
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PropertyKey
    {
        public Guid fmtid;
        public uint pid;
    }

    [StructLayout(LayoutKind.Explicit, Size = 16)]
    struct PropVariant
    {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr value;
    }

    [DllImport("ole32.dll")]
    static extern int PropVariantClear(ref PropVariant pvar);

    static readonly Guid IID_IAudioEndpointVolume = new Guid("5CDF2C82-841E-4546-9722-0CF74078229A");
    static readonly PropertyKey PKEY_Device_FriendlyName = new PropertyKey()
    {
        fmtid = new Guid("a45c254e-df1c-4efd-8020-67d146a850e0"),
        pid = 14
    };

    static IMMDeviceEnumerator NewEnumerator()
    {
        return (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
    }

    static string FriendlyName(IMMDevice dev)
    {
        try
        {
            IPropertyStore store;
            if (dev.OpenPropertyStore(0, out store) != 0 || store == null) return "";
            PropertyKey key = PKEY_Device_FriendlyName;
            PropVariant pv = new PropVariant();
            string result = "";
            if (store.GetValue(ref key, out pv) == 0 && pv.vt == 31)
                result = Marshal.PtrToStringUni(pv.value);
            PropVariantClear(ref pv);
            return result;
        }
        catch
        {
            return "";
        }
    }

    static IMMDevice Find(int dataFlow, string paren)
    {
        try
        {
            IMMDeviceEnumerator e = NewEnumerator();
            IMMDeviceCollection coll;
            if (e.EnumAudioEndpoints(dataFlow, DEVICE_STATE_ACTIVE, out coll) != 0 || coll == null) return null;
            int count;
            coll.GetCount(out count);
            for (int i = 0; i < count; i++)
            {
                IMMDevice dev;
                coll.Item(i, out dev);
                if (dev == null) continue;
                string name = FriendlyName(dev);
                if (!string.IsNullOrEmpty(name) && name.Contains("(" + paren + ")"))
                    return dev;
            }
        }
        catch
        {
        }
        return null;
    }

    static IAudioEndpointVolume Volume(IMMDevice dev)
    {
        try
        {
            object obj;
            Guid iid = IID_IAudioEndpointVolume;
            if (dev.Activate(ref iid, CLSCTX_INPROC_SERVER, IntPtr.Zero, out obj) != 0 || obj == null) return null;
            return (IAudioEndpointVolume)obj;
        }
        catch
        {
            return null;
        }
    }

    public static string Name(int dataFlow, string paren)
    {
        IMMDevice dev = Find(dataFlow, paren);
        return dev == null ? "" : FriendlyName(dev);
    }

    public static float Scalar(int dataFlow, string paren)
    {
        IMMDevice dev = Find(dataFlow, paren);
        if (dev == null) return -1f;
        IAudioEndpointVolume vol = Volume(dev);
        if (vol == null) return -1f;
        float level;
        if (vol.GetMasterVolumeLevelScalar(out level) != 0) return -1f;
        return level;
    }

    public static bool Muted(int dataFlow, string paren)
    {
        IMMDevice dev = Find(dataFlow, paren);
        if (dev == null) return false;
        IAudioEndpointVolume vol = Volume(dev);
        if (vol == null) return false;
        bool mute;
        return vol.GetMute(out mute) == 0 && mute;
    }

    public static bool SetScalar(int dataFlow, string paren, float scalar)
    {
        IMMDevice dev = Find(dataFlow, paren);
        if (dev == null) return false;
        IAudioEndpointVolume vol = Volume(dev);
        if (vol == null) return false;
        Guid ctx = Guid.Empty;
        return vol.SetMasterVolumeLevelScalar(scalar, ref ctx) == 0;
    }
}
"@ -Language CSharp

function Get-EndpointInfo([int]$flow, [string]$p)
{
    $name = [GnosAudio]::Name($flow, $p)
    if ([string]::IsNullOrEmpty($name))
    {
        return [PSCustomObject]@{ available = $false; percent = 0; muted = $false; name = "" }
    }
    $scalar = [GnosAudio]::Scalar($flow, $p)
    $pct = 0
    if ($scalar -ge 0) { $pct = [int][Math]::Round($scalar * 100) }
    $muted = [GnosAudio]::Muted($flow, $p)
    return [PSCustomObject]@{ available = $true; percent = $pct; muted = $muted; name = $name }
}

$setOk = $true
if ($action -eq 'set')
{
    $flow = 0
    if ($which -eq 'rx') { $flow = 1 }
    $val = 0.0
    [double]::TryParse($percentText, [ref]$val) | Out-Null
    $setOk = [GnosAudio]::SetScalar($flow, $paren, ($val / 100.0))
}

$rx = Get-EndpointInfo 1 $paren
$tx = Get-EndpointInfo 0 $paren

[PSCustomObject]@{
    ok = $setOk
    rx = $rx
    tx = $tx
} | ConvertTo-Json -Compress
'''


def _paren_of(name: str) -> str:
    """Klammerinhalt eines Windows-Anzeigenamens (ohne Klammern)."""
    m = re.search(r"\(([^()]*)\)", name or "")
    return m.group(1).strip() if m else ""


def valid_paren(paren: str) -> bool:
    """Prueft den Klammerinhalt gegen das erlaubte Muster."""
    return bool(paren) and bool(_PAREN_RE.fullmatch(paren))


def match_render(capture_name: str, render_names: list) -> str:
    """Render-Namen zur Capture-Karte finden (gleicher Klammerinhalt).

    "Mikrofon (USB Audio Device)" -> "Lautsprecher (USB Audio Device)".
    """
    paren = _paren_of(capture_name)
    if not paren:
        return ""
    for name in render_names or []:
        if paren == _paren_of(name):
            return name
    return ""


def _empty_controls() -> dict:
    return {
        "rx": {"available": False, "percent": 0, "muted": False, "name": ""},
        "tx": {"available": False, "percent": 0, "muted": False, "name": ""},
    }


def _parse_ps_json(text: Optional[str]) -> Optional[dict]:
    text = (text or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _run_ps(paren: str, action: str, which: str = "",
            percent: Optional[int] = None, run=subprocess.run):
    env = {**os.environ, "GNOS_PAREN": paren, "GNOS_ACTION": action}
    if action == "set":
        env["GNOS_WHICH"] = which
        env["GNOS_PERCENT"] = str(percent)
    encoded = base64.b64encode(_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
    cmd = ["powershell", "-NoProfile", "-NonInteractive",
           "-EncodedCommand", encoded]
    try:
        res = run(cmd, capture_output=True, text=True, timeout=_TIMEOUT,
                  encoding="utf-8", errors="replace", env=env,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(res, "returncode", 1) != 0:
        return None
    return res.stdout or ""


def _control_entry(raw) -> dict:
    raw = raw or {}
    return {"available": bool(raw.get("available")),
            "percent": int(raw.get("percent") or 0),
            "muted": bool(raw.get("muted")),
            "name": str(raw.get("name") or "")}


def win_get(paren: str, run=subprocess.run) -> dict:
    """RX (Capture) und TX (Render) eines Endpunkts lesen."""
    if not valid_paren(paren):
        return _empty_controls()
    data = _parse_ps_json(_run_ps(paren, "get", run=run))
    if data is None:
        return _empty_controls()
    return {"rx": _control_entry(data.get("rx")),
            "tx": _control_entry(data.get("tx"))}


def win_set(paren: str, which: str, percent: int, run=subprocess.run) -> dict:
    """RX/TX eines Endpunkts auf ``percent`` setzen."""
    if not valid_paren(paren):
        return {"ok": False, "error": "invalid device name"}
    if which not in ("rx", "tx"):
        return {"ok": False, "error": "invalid channel"}
    data = _parse_ps_json(_run_ps(paren, "set", which=which, percent=percent,
                                  run=run))
    if data is None:
        return {"ok": False, "error": "no response from mixer"}
    if data.get("ok") is False:
        return {"ok": False, "error": "device not found"}
    return {"ok": True, "percent": int(percent)}
