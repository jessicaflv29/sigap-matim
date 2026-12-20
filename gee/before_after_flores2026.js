/************************************************************************
 WEBGIS PASCAGEMPA MANGGARAI TIMUR – VERSI GEE CODE EDITOR (JavaScript)
 Terjemahan 1:1 dari gee/update_gee.py yang dipakai WebGIS
 (Kelompok 14 PRGG 2026). Data, indeks, koreksi musim, ambang, dan
 statistik SAMA dengan yang tampil di website.

 - Versi Python (website) jalan otomatis tiap 6 jam via GitHub Actions.
 - Versi ini dijalankan MANUAL di Code Editor; hasil tampil di peta GEE
   dan bisa diekspor ke Google Drive.
 - Agar angka sama persis dengan website, isi POST_END dengan tanggal
   akhir di data/gee_stats.json ("metode" -> "sesudah").

 Hasil = INDIKASI perubahan lahan, bukan kelas kerusakan bangunan
 terverifikasi.
*************************************************************************/

// =====================================================================
// A. PARAMETER
// =====================================================================
// GANTI dengan path asset batas kecamatan BIG milikmu (12 kecamatan, kolom NAMOBJ & KDCPUM)
var ASSET_BATAS = 'projects/ee-jessicaflavindetadwik/assets/batas_kecamatan_matim';
var KOLOM_NAMA  = 'NAMOBJ';
var KOLOM_KODE  = 'KDCPUM';

var SEBELUM       = ['2026-05-01', '2026-08-14'];   // jendela pra-gempa (akhir eksklusif)
var SESUDAH_MULAI = '2026-08-16';
var POST_END      = ee.Date(Date.now()).format('YYYY-MM-dd');  // atau mis. '2026-12-12'

var AMBANG_DNDVI     = -0.15;  // penurunan NDVI dianggap "vegetasi hilang"
var AMBANG_NDVI_AWAL = 0.3;    // hanya piksel yang sebelumnya bervegetasi
var AMBANG_SAR_DB    = 3.0;    // |log-ratio VV| dianggap "berubah"
var CS_THRESHOLD     = 0.6;    // Cloud Score+ (0.5–0.65)
var ORBIT_PASS       = 'DESCENDING';
var AMBANG_LERENG    = 15;     // derajat; kandidat longsor hanya di lereng >= nilai ini
var AMBANG_DBSI      = 0.10;   // kenaikan BSI dianggap "tanah terbuka baru"
var AMBANG_DMNDWI    = 0.20;   // kenaikan MNDWI dianggap "genangan/air baru"
var KOREKSI_MUSIM    = true;   // bandingkan dengan periode yang sama tahun 2025

var DRIVE_FOLDER = 'PRGG_Manggarai_Timur';

// =====================================================================
// B. BATAS KECAMATAN
// =====================================================================
var kec = ee.FeatureCollection(ASSET_BATAS);
var geom = kec.geometry();
var aoi = geom.bounds();
var sesudah = [SESUDAH_MULAI, POST_END];

Map.centerObject(kec, 10);
print('Jumlah kecamatan (harus 12):', kec.size());

// =====================================================================
// C. SENTINEL-2 + CLOUD SCORE+
// =====================================================================
var cs = ee.ImageCollection('GOOGLE/CLOUD_SCORE_PLUS/V1/S2_HARMONIZED');

function s2Koleksi(a, b) {
  return ee.ImageCollection('COPERNICUS/S2_SR_HARMONIZED')
    .filterBounds(aoi).filterDate(a, b)
    .linkCollection(cs, ['cs_cdf'])
    .map(function (i) {
      return i.updateMask(i.select('cs_cdf').gte(CS_THRESHOLD))
        .select(['B2', 'B3', 'B4', 'B8', 'B11']).divide(10000);
    });
}
function s2Median(a, b) { return s2Koleksi(a, b).median().clip(geom); }

// NDVI, NDBI, BSI, MNDWI dari komposit Sentinel-2 (reflektansi 0–1)
function indeks(img) {
  var ndvi  = img.normalizedDifference(['B8', 'B4']).rename('ndvi');    // vegetasi (Rouse et al., 1974)
  var ndbi  = img.normalizedDifference(['B11', 'B8']).rename('ndbi');   // terbangun/tanah kering (Zha et al., 2003)
  var mndwi = img.normalizedDifference(['B3', 'B11']).rename('mndwi');  // air terbuka (Xu, 2006)
  var bsi = img.expression('((S + R) - (N + B)) / ((S + R) + (N + B))', {   // tanah terbuka (Rikimaru et al., 2002)
    S: img.select('B11'), R: img.select('B4'), N: img.select('B8'), B: img.select('B2')
  }).rename('bsi');
  return ndvi.addBands([ndbi, bsi, mndwi]);
}

print('Scene S2 sebelum / sesudah:',
  s2Koleksi(SEBELUM[0], SEBELUM[1]).size(), s2Koleksi(sesudah[0], sesudah[1]).size());

var s2Pre = s2Median(SEBELUM[0], SEBELUM[1]);
var s2Post = s2Median(sesudah[0], sesudah[1]);
var ixPre = indeks(s2Pre), ixPost = indeks(s2Post);
var delta = ixPost.subtract(ixPre);                    // band: ndvi, ndbi, bsi, mndwi
var ndviPre = ixPre.select('ndvi');
var dndvi = delta.select('ndvi').rename('dndvi');

// =====================================================================
// D. KOREKSI MUSIM (periode sama tahun 2025, difference-in-differences)
// =====================================================================
function mundur(tgl) { return ee.Date(tgl).advance(-1, 'year'); }

var anom = delta;
if (KOREKSI_MUSIM) {
  print('Scene S2 baseline 2025 sebelum / sesudah:',
    s2Koleksi(mundur(SEBELUM[0]), mundur(SEBELUM[1])).size(),
    s2Koleksi(mundur(sesudah[0]), mundur(sesudah[1])).size());
  var deltaBase = indeks(s2Median(mundur(sesudah[0]), mundur(sesudah[1])))
    .subtract(indeks(s2Median(mundur(SEBELUM[0]), mundur(SEBELUM[1]))));
  anom = delta.subtract(deltaBase);                    // perubahan di luar pola musiman normal
}
var dndviAnom = anom.select('ndvi').rename('dndvi_anom');

// =====================================================================
// E. LERENG (NASADEM 30 m) DAN MASKER PERUBAHAN
// =====================================================================
var lereng = ee.Terrain.slope(ee.Image('NASA/NASADEM_HGT/001').select('elevation')).clip(geom);

var vegHilang       = dndviAnom.lte(AMBANG_DNDVI).and(ndviPre.gte(AMBANG_NDVI_AWAL));
var kandidatLongsor = vegHilang.and(lereng.gte(AMBANG_LERENG)).and(anom.select('bsi').gte(0));
var tanahTerbuka    = anom.select('bsi').gte(AMBANG_DBSI);
var airBaru         = anom.select('mndwi').gte(AMBANG_DMNDWI);

// =====================================================================
// F. SENTINEL-1 LOG-RATIO (VV)
// =====================================================================
function s1Col(a, b, orbit) {
  var col = ee.ImageCollection('COPERNICUS/S1_GRD').filterBounds(aoi).filterDate(a, b)
    .filter(ee.Filter.eq('instrumentMode', 'IW'))
    .filter(ee.Filter.listContains('transmitterReceiverPolarisation', 'VV'));
  if (orbit) col = col.filter(ee.Filter.eq('orbitProperties_pass', orbit));
  return col.select('VV');
}

// Sama dengan Python: jika scene orbit pilihan kosong, pakai semua orbit
var orbitDipakai = ORBIT_PASS;
var cekPre  = s1Col(SEBELUM[0], SEBELUM[1], ORBIT_PASS).size().getInfo();
var cekPost = s1Col(sesudah[0], sesudah[1], ORBIT_PASS).size().getInfo();
if (cekPre === 0 || cekPost === 0) {
  print('Peringatan: scene S1 ' + ORBIT_PASS + ' kosong; memakai semua orbit.');
  orbitDipakai = null;
}
print('Scene S1 (' + (orbitDipakai || 'ASC+DESC') + ') sebelum / sesudah:',
  s1Col(SEBELUM[0], SEBELUM[1], orbitDipakai).size(), s1Col(sesudah[0], sesudah[1], orbitDipakai).size());

function s1(a, b) { return s1Col(a, b, orbitDipakai).mean().focalMedian(30, 'circle', 'meters'); }
var logratio = s1(sesudah[0], sesudah[1]).subtract(s1(SEBELUM[0], SEBELUM[1])).rename('lr').clip(geom);
var sarUbah = logratio.abs().gte(AMBANG_SAR_DB);

// =====================================================================
// G. LAYER PETA (sama dengan layer di WebGIS)
// =====================================================================
var visRGB   = {bands: ['B4', 'B3', 'B2'], min: 0.02, max: 0.18, gamma: 1.2};
var visNDVI  = {min: 0, max: 0.85, palette: ['a50026', 'f46d43', 'fee08b', 'd9ef8b', '66bd63', '006837']};
var visNDBI  = {min: -0.5, max: 0.3, palette: ['2b83ba', 'abdda4', 'ffffbf', 'fdae61', 'd7191c']};
var visBSI   = {min: -0.4, max: 0.3, palette: ['1a9641', 'a6d96a', 'ffffbf', 'fdae61', '8c510a']};
var visMNDWI = {min: -0.6, max: 0.4, palette: ['f7f7f7', 'c6dbef', '6baed6', '2171b5', '08306b']};
var visD     = {min: -0.4, max: 0.4, palette: ['8e0152', 'de77ae', 'f7f7f7', '7fbc41', '276419']};
var visUp    = {min: -0.3, max: 0.3, palette: ['2166ac', '92c5de', 'f7f7f7', 'f4a582', 'b2182b']};
var visLR    = {min: -4, max: 4, palette: ['2166ac', '92c5de', 'f7f7f7', 'f4a582', 'b2182b']};

// Pasangan sebelum / sesudah
Map.addLayer(s2Pre,  visRGB, 'Sentinel-2 warna asli – sebelum', false);
Map.addLayer(s2Post, visRGB, 'Sentinel-2 warna asli – sesudah', true);
Map.addLayer(ixPre.select('ndvi'),   visNDVI,  'NDVI sebelum', false);
Map.addLayer(ixPost.select('ndvi'),  visNDVI,  'NDVI sesudah', false);
Map.addLayer(ixPre.select('bsi'),    visBSI,   'BSI sebelum', false);
Map.addLayer(ixPost.select('bsi'),   visBSI,   'BSI sesudah', false);
Map.addLayer(ixPre.select('ndbi'),   visNDBI,  'NDBI sebelum', false);
Map.addLayer(ixPost.select('ndbi'),  visNDBI,  'NDBI sesudah', false);
Map.addLayer(ixPre.select('mndwi'),  visMNDWI, 'MNDWI sebelum', false);
Map.addLayer(ixPost.select('mndwi'), visMNDWI, 'MNDWI sesudah', false);

// Layer perubahan
Map.addLayer(dndviAnom, visD, 'Anomali NDVI terkoreksi musim (merah = berkurang)', false);
Map.addLayer(anom.select('bsi'),   visUp, 'Perubahan BSI (merah = tanah terbuka bertambah)', false);
Map.addLayer(anom.select('mndwi'), visUp, 'Perubahan MNDWI (merah = air/genangan bertambah)', false);
Map.addLayer(dndvi, visD, 'Selisih NDVI mentah (tanpa koreksi musim)', false);
Map.addLayer(logratio, visLR, 'Perubahan backscatter Sentinel-1 (dB)', false);
Map.addLayer(kandidatLongsor.selfMask(), {palette: ['d7301f']},
  'Kandidat longsor (vegetasi hilang di lereng >= ' + AMBANG_LERENG + '°)', true);
Map.addLayer(kec.style({color: 'FFFF00', fillColor: '00000000', width: 1.5}), {}, 'Batas kecamatan');

// =====================================================================
// H. STATISTIK PER KECAMATAN (kolom sama dengan data/gee_stats.json)
// =====================================================================
var ha = ee.Image.pixelArea().divide(1e4);
var stack = ha.rename('luas_ha')
  .addBands(ha.updateMask(vegHilang).rename('ha_vegetasi_turun'))
  .addBands(ha.updateMask(kandidatLongsor).rename('ha_kandidat_longsor'))
  .addBands(ha.updateMask(tanahTerbuka).rename('ha_tanah_terbuka'))
  .addBands(ha.updateMask(airBaru).rename('ha_air_baru'))
  .addBands(ha.updateMask(sarUbah).rename('ha_sar_berubah'));

var sums = stack.reduceRegions({collection: kec, reducer: ee.Reducer.sum(), scale: 20, tileScale: 4});
var rata = dndviAnom.rename('mean_dndvi')
  .addBands(anom.select(['ndbi', 'bsi', 'mndwi']).rename(['mean_dndbi', 'mean_dbsi', 'mean_dmndwi']));
var stats = rata.reduceRegions({collection: sums, reducer: ee.Reducer.mean(), scale: 20, tileScale: 4})
  .map(function (f) {
    return ee.Feature(null, {
      kecamatan: f.get(KOLOM_NAMA), kode: f.get(KOLOM_KODE),
      luas_ha: ee.Number(f.get('luas_ha')).round(),
      ha_vegetasi_turun: ee.Number(f.get('ha_vegetasi_turun')).round(),
      ha_kandidat_longsor: ee.Number(f.get('ha_kandidat_longsor')).round(),
      ha_tanah_terbuka: ee.Number(f.get('ha_tanah_terbuka')).round(),
      ha_air_baru: ee.Number(f.get('ha_air_baru')).round(),
      ha_sar_berubah: ee.Number(f.get('ha_sar_berubah')).round(),
      mean_dndvi: f.get('mean_dndvi'), mean_dndbi: f.get('mean_dndbi'),
      mean_dbsi: f.get('mean_dbsi'), mean_dmndwi: f.get('mean_dmndwi')
    });
  });

print('Statistik perubahan lahan per kecamatan:', stats);

// =====================================================================
// I. EKSPOR KE GOOGLE DRIVE (jalankan dari tab Tasks)
// =====================================================================
Export.table.toDrive({
  collection: stats, description: 'gee_stats_per_kecamatan', folder: DRIVE_FOLDER,
  fileNamePrefix: 'gee_stats_per_kecamatan', fileFormat: 'CSV',
  selectors: ['kode', 'kecamatan', 'luas_ha', 'ha_vegetasi_turun', 'ha_kandidat_longsor', 'ha_tanah_terbuka',
              'ha_air_baru', 'ha_sar_berubah', 'mean_dndvi', 'mean_dndbi', 'mean_dbsi', 'mean_dmndwi']
});

function eksporRaster(img, nama, skala) {
  Export.image.toDrive({image: img.toFloat(), description: nama, folder: DRIVE_FOLDER, fileNamePrefix: nama,
    region: geom, scale: skala, crs: 'EPSG:32751', maxPixels: 1e13, fileFormat: 'GeoTIFF'});
}
eksporRaster(dndviAnom, 'anomali_dndvi', 10);
eksporRaster(anom.select('bsi'), 'anomali_dbsi', 20);
eksporRaster(anom.select('mndwi'), 'anomali_dmndwi', 20);
eksporRaster(logratio, 's1_logratio_vv_db', 20);
eksporRaster(kandidatLongsor.selfMask(), 'kandidat_longsor', 20);
