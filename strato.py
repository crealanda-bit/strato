# Stratosfeerwind: gemiddelde westenwind op 60N, per lid, elke dag om 12 UTC.
# Maakt site/ecmwf.json, gfs.json, gem.json en icon.json.
import json, os, tempfile, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import eccodes as ec

SITE = os.environ.get("SITE", "")

def get(url, bereik=None, methode="GET"):
    h = {"User-Agent": "weerdata-strato"}
    if bereik: h["Range"] = "bytes=" + bereik
    for poging in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h, method=methode), timeout=120) as r:
                return r.read()
        except Exception as e:
            if poging == 2 or getattr(e, "code", 0) == 404: raise
            time.sleep(5)

def bestaat(url):
    try: get(url, methode="HEAD"); return True
    except Exception: return False

def berichten(data):
    with tempfile.TemporaryFile() as f:
        f.write(data); f.seek(0)
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            yield g
            ec.codes_release(g)

def zonaal(data):
    """{lid: gemiddelde u op 60N} uit een GRIB met regulier raster."""
    uit = {}
    for g in berichten(data):
        lat = ec.codes_get_array(g, "latitudes")
        u = ec.codes_get_values(g)[np.abs(lat - 60) < 0.01]
        uit[ec.codes_get(g, "number")] = float(u.mean())
    return uit

def stappen(t, eind):  # alle tijdstappen die op 12 UTC vallen
    return list(range((12 - time.gmtime(t).tm_hour) % 24, eind + 1, 24))

def runs(uren):
    nu = int(time.time()) // (uren * 3600) * uren * 3600
    return [nu - i * uren * 3600 for i in range(8)]

# ---- GEFS (NOAA), 31 leden ----
def gfs_url(t, lid, s):
    d, h = time.strftime("%Y%m%d %H", time.gmtime(t)).split()
    naam = "gec00" if lid == 0 else f"gep{lid:02d}"
    return f"https://noaa-gefs-pds.s3.amazonaws.com/gefs.{d}/{h}/atmos/pgrb2ap5/{naam}.t{h}z.pgrb2a.0p50.f{s:03d}"

def gfs_nieuwste():
    return next(t for t in runs(6) if bestaat(gfs_url(t, 30, 384) + ".idx"))

def gfs(t):
    def haal(taak):
        lid, s = taak
        r = get(gfs_url(t, lid, s) + ".idx").decode().splitlines()
        i = next(i for i, x in enumerate(r) if ":UGRD:10 mb:" in x)
        eind = int(r[i + 1].split(":")[1]) - 1
        data = get(gfs_url(t, lid, s), f"{r[i].split(':')[1]}-{eind}")
        return s, lid, next(iter(zonaal(data).values()))
    with ThreadPoolExecutor(12) as p:
        uit = {}
        for s, lid, u in p.map(haal, [(l, s) for s in stappen(t, 384) for l in range(31)]):
            uit.setdefault(s, {})[lid] = u
    return uit

# ---- GEPS (Canada), 21 leden ----
def gem_url(t, s):
    d, h = time.strftime("%Y%m%d %H", time.gmtime(t)).split()
    return (f"https://dd.weather.gc.ca/{d}/WXO-DD/ensemble/geps/grib2/raw/{h}/{s:03d}/"
            f"CMC_geps-raw_UGRD_ISBL_0010_latlon0p5x0p5_{d}{h}_P{s:03d}_allmbrs.grib2")

def gem_nieuwste():
    return next(t for t in runs(12) if bestaat(gem_url(t, 384)))

def gem(t):
    return {s: zonaal(get(gem_url(t, s))) for s in stappen(t, 384)}

# ---- ECMWF ENS, 50 leden ----
# Zelf per stukje downloaden: weigert een bron, dan meteen de volgende.
EC_BRONNEN = (
    "https://storage.googleapis.com/ecmwf-open-data",
    "https://ai4edataeuwest.blob.core.windows.net/ecmwf",
    "https://data.ecmwf.int/forecasts",
    "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com",
)

def ec_pad(t, s):
    d, h = time.strftime("%Y%m%d %H", time.gmtime(t)).split()
    return f"/{d}/{h}z/ifs/0p25/enfo/{d}{h}0000-{s}h-enfo-ef"

def ecmwf_nieuwste():  # alleen 00 en 12 UTC gaan tot 360 uur
    return next(t for t in runs(12) if any(bestaat(b + ec_pad(t, 360) + ".index") for b in EC_BRONNEN))

def ec_stap(t, s):
    for basis in EC_BRONNEN:
        try:
            url = basis + ec_pad(t, s)
            regels = [json.loads(x) for x in get(url + ".index").decode().splitlines()]
            delen = [r for r in regels if r.get("param") == "u" and r.get("levelist") == "10" and r.get("type") == "pf"]
            if len(delen) < 50: raise ValueError(f"maar {len(delen)} leden")
            def haal(r):
                return get(url + ".grib2", f"{r['_offset']}-{r['_offset'] + r['_length'] - 1}")
            with ThreadPoolExecutor(4) as p:
                uit = zonaal(b"".join(p.map(haal, delen)))
            print("ecmwf stap", s, "via", basis.split("/")[2], flush=True)
            return uit
        except Exception as e:
            print("ecmwf", s, basis.split("/")[2], "lukt niet:", e, flush=True)
    raise RuntimeError(f"geen bron voor stap {s}")

def ecmwf(t):
    return {s: ec_stap(t, s) for s in stappen(t, 360)}

# ---- ICON (DWD): hoofdberekening, hoogste open niveau is 30 hPa ----
def icon_url(t, veld, s, vlak=True):
    run = time.strftime("%Y-%m-%dT%H%%3A00", time.gmtime(t))
    laag = "/lvt1/100/lv1/3000" if vlak else ""
    return f"https://opendata.dwd.de/weather/nwp/v1/m/icon/p/{veld}{laag}/r/{run}/s/PT{s:03d}H00M.grib2"

def icon_nieuwste():
    return next(t for t in runs(12) if bestaat(icon_url(t, "U", 180)))

def icon(t):
    lat = None
    for g in berichten(get(icon_url(t, "CLAT", 0, False))):
        lat = ec.codes_get_values(g)
    if np.abs(lat).max() < 1.6: lat = np.degrees(lat)
    ring = np.abs(lat - 60) < 0.25
    uit = {}
    for s in stappen(t, 180):
        for g in berichten(get(icon_url(t, "U", s))):
            uit[s] = {0: float(ec.codes_get_values(g)[ring].mean())}
    return uit

MODELLEN = {  # naam: (nieuwste run, ophalen, niveau, uren tussen runs, laatste uur)
    "ecmwf": (ecmwf_nieuwste, ecmwf, 10, 12, 360),
    "gfs": (gfs_nieuwste, gfs, 10, 6, 384),
    "gem": (gem_nieuwste, gem, 10, 12, 384),
    "icon": (icon_nieuwste, icon, 30, 12, 180),
}

def main():
    os.makedirs("site", exist_ok=True)
    nieuw = False
    for naam, (nieuwste, haal, lv, om, eind) in MODELLEN.items():
        try: oud = json.loads(get(f"{SITE}/{naam}.json?t={int(time.time())}"))
        except Exception: oud = None
        data = oud
        try:
            t = nieuwste()
            if not oud or oud["run"] != t:
                v = haal(t)
                s = sorted(v)
                leden = sorted(v[s[0]])
                data = dict(run=t, binnen=int(time.time()), om=om, uur=eind, lv=lv,
                            t=[time.strftime("%Y-%m-%d", time.gmtime(t + x * 3600)) for x in s],
                            m=[[round(v[x][l], 1) if l in v[x] else None for x in s] for l in leden])
                nieuw = True
                print(naam, "nieuw:", len(leden), "leden", flush=True)
        except Exception as e:
            print(naam, "mislukt:", repr(e), flush=True)  # oude data blijft staan
        if data:
            with open(f"site/{naam}.json", "w") as f: json.dump(data, f, separators=(",", ":"))
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as f:
        f.write(f"nieuw={'ja' if nieuw else 'nee'}\n")

main()
