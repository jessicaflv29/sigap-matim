"""
Pembaruan otomatis hasil Google Earth Engine untuk WebGIS pascagempa Manggarai Timur.

Dijalankan oleh GitHub Actions (.github/workflows/update-gee.yml) secara terjadwal,
atau manual di laptop:  python gee/update_gee.py

Keluaran:
  data/gee_layers.json  URL tile XYZ: Sentinel-2 RGB, NDVI, NDBI, BSI, MNDWI (sebelum/sesudah),
                        dNDVI terkoreksi musim, kandidat longsor, dBSI, dMNDWI, S1 log-ratio
  data/gee_stats.json   statistik perubahan lahan per kecamatan (ha)

Koreksi musim: Agustus–Oktober adalah puncak kemarau di NTT, sehingga NDVI turun
alami. Perubahan 2026 dibandingkan dengan perubahan pada periode yang sama tahun 2025
(difference-in-differences): anomali = (sesudah - sebelum)_2026 - (sesudah - sebelum)_2025.

Jendela "sesudah" berakhir pada hari skrip dijalankan, jadi setiap citra baru yang
masuk ke katalog GEE otomatis ikut terpakai.

Kredensial:
  - GitHub Actions: secret GEE_SERVICE_ACCOUNT_KEY (isi file JSON kunci service account)
                    dan GEE_PROJECT (ID Google Cloud project yang terdaftar di Earth Engine).
                    Jika GEE_PROJECT kosong, project_id dari file kunci yang dipakai.
  - Laptop: jalankan `earthengine authenticate` sekali, lalu set GEE_PROJECT:
      PowerShell : $env:GEE_PROJECT="ee-jessicaflavindetadwik"
      CMD        : set GEE_PROJECT=ee-jessicaflavindetadwik
"""
import datetime as dt
import json
import os
import pathlib
import sys

import ee

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

# ---------------- Parameter ----------------
TGL_GEMPA = "2026-08-15"
SEBELUM = ("2026-05-01", "2026-08-14")
SESUDAH_MULAI = "2026-08-16"
AMBANG_DNDVI = -0.15    # penurunan NDVI dianggap "vegetasi hilang"
AMBANG_NDVI_AWAL = 0.3  # hanya piksel yang sebelumnya bervegetasi
AMBANG_SAR_DB = 3.0     # |log-ratio VV| dianggap "berubah"
CS_THRESHOLD = 0.6      # Cloud Score+ (0.5–0.65)
AMBANG_LERENG = 15      # derajat; kandidat longsor hanya di lereng >= nilai ini
AMBANG_DBSI = 0.10      # kenaikan BSI dianggap "tanah terbuka baru"
AMBANG_DMNDWI = 0.20    # kenaikan MNDWI dianggap "genangan/air baru"
KOREKSI_MUSIM = True    # bandingkan dengan periode yang sama tahun 2025
ORBIT_PASS = "DESCENDING"


def init():
    project = (os.environ.get("GEE_PROJECT") or "").strip() or None
    key = (os.environ.get("GEE_SERVICE_ACCOUNT_KEY") or "").strip()
    if key:
        info = json.loads(key)
        project = project or info.get("project_id")
        creds = ee.ServiceAccountCredentials(info["client_email"], key_data=key)
        ee.Initialize(creds, project=project)
        print("Login service account:", info["client_email"], "| project:", project)
    else:
        if not project:
            sys.exit("GEE_PROJECT belum di-set. Lihat docstring di awal file ini.")
        ee.Initialize(project=project)
        print("Login akun pribadi | project:", project)


def main():
    init()
    hari_ini = dt.date.today().isoformat()
    sesudah = (SESUDAH_MULAI, hari_ini)

    batas_gj = json.loads((DATA / "batas_kecamatan.geojson").read_text(encoding="utf-8"))
    feats = [ee.Feature(f["geometry"], {"kecamatan": f["properties"].get("NAMOBJ")}) for f in batas_gj["features"]]
    kec = ee.FeatureCollection(feats)
    geom = kec.geometry()
    aoi = geom.bounds()

    # ---------- Sentinel-2 + Cloud Score+ ----------
    cs = ee.ImageCollection("GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED")

    def s2_median(rng):
        col = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
               .filterBounds(aoi).filterDate(rng[0], rng[1])
               .linkCollection(cs, ["cs_cdf"])
               .map(lambda i: i.updateMask(i.select("cs_cdf").gte(CS_THRESHOLD))
                    .select(["B2", "B3", "B4", "B8", "B11"]).divide(10000)))
        return col.median().clip(geom), col.size().getInfo()

    def indeks(img):
        """NDVI, NDBI, BSI, MNDWI dari komposit Sentinel-2 (reflektansi 0–1)."""
        ndvi = img.normalizedDifference(["B8", "B4"]).rename("ndvi")              # vegetasi (Rouse et al., 1974)
        ndbi = img.normalizedDifference(["B11", "B8"]).rename("ndbi")             # terbangun/tanah kering (Zha et al., 2003)
        mndwi = img.normalizedDifference(["B3", "B11"]).rename("mndwi")           # air terbuka (Xu, 2006)
        bsi = img.expression("((S + R) - (N + B)) / ((S + R) + (N + B))",         # tanah terbuka (Rikimaru et al., 2002)
                             {"S": img.select("B11"), "R": img.select("B4"),
                              "N": img.select("B8"), "B": img.select("B2")}).rename("bsi")
        return ndvi.addBands([ndbi, bsi, mndwi])

    s2_pre, n_pre = s2_median(SEBELUM)
    s2_post, n_post = s2_median(sesudah)
    print(f"Scene S2: sebelum={n_pre}, sesudah={n_post}")
    if n_pre == 0 or n_post == 0:
        sys.exit("Tidak ada scene Sentinel-2 pada salah satu periode. Periksa tanggal/AOI.")

    ix_pre, ix_post = indeks(s2_pre), indeks(s2_post)
    delta = ix_post.subtract(ix_pre)                     # band: ndvi, ndbi, bsi, mndwi
    ndvi_pre, ndvi_post = ix_pre.select("ndvi"), ix_post.select("ndvi")
    dndvi = delta.select("ndvi").rename("dndvi")

    # ---------- Koreksi musim (periode sama tahun 2025) ----------
    def geser_tahun(tgl, n=-1):
        d = dt.date.fromisoformat(tgl)
        return d.replace(year=d.year + n).isoformat()

    n_base_pre = n_base_post = 0
    if KOREKSI_MUSIM:
        base_pre, n_base_pre = s2_median((geser_tahun(SEBELUM[0]), geser_tahun(SEBELUM[1])))
        base_post, n_base_post = s2_median((geser_tahun(sesudah[0]), geser_tahun(sesudah[1])))
        print(f"Scene S2 baseline 2025: sebelum={n_base_pre}, sesudah={n_base_post}")
    if KOREKSI_MUSIM and n_base_pre and n_base_post:
        delta_base = indeks(base_post).subtract(indeks(base_pre))
        anom = delta.subtract(delta_base)                # perubahan di luar pola musiman normal
        metode_musim = "difference-in-differences terhadap periode sama 2025"
    else:
        anom = delta
        metode_musim = "tanpa koreksi musim (baseline 2025 tidak tersedia)"
    dndvi_anom = anom.select("ndvi").rename("dndvi_anom")

    # ---------- Lereng (NASADEM 30 m) ----------
    dem = ee.Image("NASA/NASADEM_HGT/001").select("elevation")
    lereng = ee.Terrain.slope(dem).clip(geom)

    veg_hilang = dndvi_anom.lte(AMBANG_DNDVI).And(ndvi_pre.gte(AMBANG_NDVI_AWAL))
    kandidat_longsor = veg_hilang.And(lereng.gte(AMBANG_LERENG)).And(anom.select("bsi").gte(0))
    tanah_terbuka = anom.select("bsi").gte(AMBANG_DBSI)
    air_baru = anom.select("mndwi").gte(AMBANG_DMNDWI)

    # ---------- Sentinel-1 log-ratio ----------
    def s1_col(rng, orbit):
        col = (ee.ImageCollection("COPERNICUS/S1_GRD").filterBounds(aoi).filterDate(rng[0], rng[1])
               .filter(ee.Filter.eq("instrumentMode", "IW"))
               .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV")))
        if orbit:
            col = col.filter(ee.Filter.eq("orbitProperties_pass", orbit))
        return col.select("VV")

    orbit = ORBIT_PASS
    n_s1_pre = s1_col(SEBELUM, orbit).size().getInfo()
    n_s1_post = s1_col(sesudah, orbit).size().getInfo()
    if n_s1_pre == 0 or n_s1_post == 0:
        print(f"Peringatan: scene S1 {orbit} kosong di salah satu periode; memakai semua orbit.")
        orbit = None
        n_s1_pre = s1_col(SEBELUM, orbit).size().getInfo()
        n_s1_post = s1_col(sesudah, orbit).size().getInfo()
    print(f"Scene S1 ({orbit or 'ASC+DESC'}): sebelum={n_s1_pre}, sesudah={n_s1_post}")
    if n_s1_pre == 0 or n_s1_post == 0:
        sys.exit("Tidak ada scene Sentinel-1 pada salah satu periode.")

    def s1(rng):
        return s1_col(rng, orbit).mean().focalMedian(30, "circle", "meters")

    logratio = s1(sesudah).subtract(s1(SEBELUM)).rename("lr").clip(geom)
    sar_ubah = logratio.abs().gte(AMBANG_SAR_DB)

    # ---------- Tile URL ----------
    vis_rgb = {"bands": ["B4", "B3", "B2"], "min": 0.02, "max": 0.18, "gamma": 1.2}
    vis_ndvi = {"min": 0, "max": 0.85, "palette": ["a50026", "f46d43", "fee08b", "d9ef8b", "66bd63", "006837"]}
    vis_ndbi = {"min": -0.5, "max": 0.3, "palette": ["2b83ba", "abdda4", "ffffbf", "fdae61", "d7191c"]}
    vis_bsi = {"min": -0.4, "max": 0.3, "palette": ["1a9641", "a6d96a", "ffffbf", "fdae61", "8c510a"]}
    vis_mndwi = {"min": -0.6, "max": 0.4, "palette": ["f7f7f7", "c6dbef", "6baed6", "2171b5", "08306b"]}
    vis_d = {"min": -0.4, "max": 0.4, "palette": ["8e0152", "de77ae", "f7f7f7", "7fbc41", "276419"]}
    vis_up = {"min": -0.3, "max": 0.3, "palette": ["2166ac", "92c5de", "f7f7f7", "f4a582", "b2182b"]}
    vis_lr = {"min": -4, "max": 4, "palette": ["2166ac", "92c5de", "f7f7f7", "f4a582", "b2182b"]}

    def url(img, vis):
        return img.getMapId(vis)["tile_fetcher"].url_format

    def mask_url(m, warna):
        return url(m.selfMask(), {"palette": [warna]})

    label_post = f"Sesudah: median 16 Agu 2026 – {dt.date.today():%d %b %Y}"

    def pasangan(id_, nama, band, vis, sumber_pre=ix_pre, sumber_post=ix_post):
        return {"id": id_, "nama": nama,
                "sebelum": {"url": url(sumber_pre.select(band), vis), "label": f"{nama.split(' (')[0]} sebelum"},
                "sesudah": {"url": url(sumber_post.select(band), vis), "label": f"{nama.split(' (')[0]} sesudah"}}

    layers = {
        "contoh": False,
        "diperbarui": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "catatan": "URL tile Earth Engine berlaku terbatas; file ini diperbarui berkala oleh GitHub Actions.",
        "pasangan": [
            {"id": "s2_rgb", "nama": "Sentinel-2 warna asli",
             "sebelum": {"url": url(s2_pre, vis_rgb), "label": "Sebelum: median Mei – 14 Agu 2026"},
             "sesudah": {"url": url(s2_post, vis_rgb), "label": label_post}},
            pasangan("ndvi", "NDVI (kehijauan vegetasi)", "ndvi", vis_ndvi),
            pasangan("bsi", "BSI (tanah terbuka)", "bsi", vis_bsi),
            pasangan("ndbi", "NDBI (terbangun/tanah kering)", "ndbi", vis_ndbi),
            pasangan("mndwi", "MNDWI (air terbuka)", "mndwi", vis_mndwi),
        ],
        "tunggal": [
            {"id": "longsor", "nama": "Kandidat longsor (vegetasi hilang di lereng ≥ %d°)" % AMBANG_LERENG,
             "url": mask_url(kandidat_longsor, "d7301f")},
            {"id": "dndvi_anom", "nama": "Anomali NDVI terkoreksi musim (merah = berkurang)", "url": url(dndvi_anom, vis_d)},
            {"id": "dbsi", "nama": "Perubahan BSI (cokelat/merah = tanah terbuka bertambah)", "url": url(anom.select("bsi"), vis_up)},
            {"id": "dmndwi", "nama": "Perubahan MNDWI (merah = air/genangan bertambah)", "url": url(anom.select("mndwi"), vis_up)},
            {"id": "dndvi", "nama": "Selisih NDVI mentah (tanpa koreksi musim)", "url": url(dndvi, vis_d)},
            {"id": "s1_logratio", "nama": "Perubahan backscatter Sentinel-1 (dB)", "url": url(logratio, vis_lr)},
        ],
    }

    # ---------- Statistik per kecamatan ----------
    ha = ee.Image.pixelArea().divide(1e4)
    stack = (ha.rename("luas_ha")
             .addBands(ha.updateMask(veg_hilang).rename("ha_vegetasi_turun"))
             .addBands(ha.updateMask(kandidat_longsor).rename("ha_kandidat_longsor"))
             .addBands(ha.updateMask(tanah_terbuka).rename("ha_tanah_terbuka"))
             .addBands(ha.updateMask(air_baru).rename("ha_air_baru"))
             .addBands(ha.updateMask(sar_ubah).rename("ha_sar_berubah")))
    sums = stack.reduceRegions(collection=kec, reducer=ee.Reducer.sum(), scale=20, tileScale=4)
    rata = (dndvi_anom.rename("mean_dndvi")
            .addBands(anom.select(["ndbi", "bsi", "mndwi"]).rename(["mean_dndbi", "mean_dbsi", "mean_dmndwi"])))
    means = rata.reduceRegions(collection=kec, reducer=ee.Reducer.mean(), scale=20, tileScale=4)

    s_info = sums.getInfo()["features"]
    m_info = {f["properties"]["kecamatan"]: f["properties"] for f in means.getInfo()["features"]}
    kolom_ha = ["ha_vegetasi_turun", "ha_kandidat_longsor", "ha_tanah_terbuka", "ha_air_baru", "ha_sar_berubah"]
    rows = []
    for f in s_info:
        p = f["properties"]
        m = m_info.get(p["kecamatan"], {})
        row = {"kecamatan": p["kecamatan"], "luas_ha": round(p.get("luas_ha") or 0)}
        row.update({k: round(p.get(k) or 0) for k in kolom_ha})
        row.update({k: round(m.get(k) or 0, 3) for k in ["mean_dndvi", "mean_dndbi", "mean_dbsi", "mean_dmndwi"]})
        rows.append(row)

    stats = {
        "contoh": False,
        "diperbarui": layers["diperbarui"],
        "metode": {"sebelum": f"{SEBELUM[0]}/{SEBELUM[1]}", "sesudah": f"{sesudah[0]}/{sesudah[1]}",
                   "koreksi_musim": metode_musim,
                   "ambang_dndvi": AMBANG_DNDVI, "ambang_ndvi_awal": AMBANG_NDVI_AWAL,
                   "ambang_lereng_derajat": AMBANG_LERENG, "ambang_dbsi": AMBANG_DBSI,
                   "ambang_dmndwi": AMBANG_DMNDWI, "ambang_sar_db": AMBANG_SAR_DB,
                   "scene_s2_sebelum": n_pre, "scene_s2_sesudah": n_post,
                   "scene_s2_baseline_2025": [n_base_pre, n_base_post],
                   "orbit_s1": orbit or "ASC+DESC",
                   "scene_s1_sebelum": n_s1_pre, "scene_s1_sesudah": n_s1_post},
        "kecamatan": rows,
    }

    (DATA / "gee_layers.json").write_text(json.dumps(layers, ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA / "gee_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Selesai:", len(rows), "kecamatan; scene S2", n_pre, "/", n_post)


if __name__ == "__main__":
    main()
