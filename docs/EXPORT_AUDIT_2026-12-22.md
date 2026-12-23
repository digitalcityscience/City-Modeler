# Export denetimi (2026-12-22)

Soru: City Modeler CityGML 2.0, CityGML 3.0 ve CityJSON'u birbirine doğru (geçerli ve semantik olarak aynı
şeyi söyleyen) yazıyor mu?

Araç: `scripts/headless/eval_export_audit.py` (ağsız eval, regresyon setinde değil). Her girdiyi açar, CityGML 3.0,
CityGML 2.0 ve CityJSON 2.0 olarak (texture açık) dışa aktarır. Her çıktı yalnız **kendi girdisiyle** karşılaştırılır
(2.0 = 3.0 eşitliği hedef değil):

- **Geçerlilik:** XSD (CityGML), CityJSON writer'ın kendi kontrolü, eklentinin geometri kontrolleri ve CityDoctor 3.17
  (yalnız CityGML; CityGML girdinin kendisi de ölçülür, taban çizgisi olarak).
- **Semantik:** girdi ve çıktı eklentinin kendi okuyucularıyla (`citygml_reader` / `cityjson_reader`) ara modele
  okunur ve her şehir nesnesi için karşılaştırılır: kimlik, tip, öznitelikler, yüzey sınıfları (sayı ve alan), pencere/kapı,
  LoD, adres, alt nesneler.

Girdiler: örnek binalar (LoD2 ve LoD3, her biri CityGML 2.0, CityGML 3.0 ve CityJSON), Railway LoD3 (2.0 ve 3.0;
pencere, kapı, baca, isim, tarih ve yükseklik içerir), texture'lı SemanticHierarchy fixture'ı. Toplam 9 girdi, 27 çıktı.

## Sonuç

**Geometri:** 27 çıktının hepsi yazıldı, CityGML çıktılarının hepsi XSD geçerli. CityDoctor bulguları **her** CityGML
çıktısında kaynağınkiyle birebir aynı. Export yeni geometri hatası eklemiyor; kaynaktaki hatalar (ör. LoD3 örneğinde
3 self-intersection, 3 non-planar, 6 unfragmented) olduğu gibi taşınıyor. Onları düzeltmek Geometry Findings / onarım
akışının işi.

**Semantik:** dört gerçek kayıp ve bir sahte bilgi bulundu ve düzeltildi:

| Bulgu | Etkisi | Düzeltme |
|---|---|---|
| Binanın `gml:name`'i hiçbir çıktıya yazılmıyordu | İsim kayboluyordu (ör. "Station KIT/KHH-1") | İçe aktarıcı adı `gml:name` özelliği olarak saklıyor; iki CityGML writer da onu yazıyor |
| Installation'lara Blender nesne adı (`ID_….001`) `gml:name` olarak yazılıyordu | Kaynakta olmayan uydurma isim | Ad yalnız kaynaktan ya da kullanıcı verdiyse yazılıyor; kimlik veya `kimlik.001` asla |
| CityGML 2.0 `measuredHeight` 3.0 ve CityJSON çıktısında kayboluyordu | Bina yüksekliği gidiyordu | 3.0 writer onu `con:height` yazıyor (measured, highestRoofEdge / lowestGroundPoint; içe aktarıcının CityJSON için yaptığıyla aynı) |
| `relationToConstruction` (3.0 / CityJSON installation) hiç saklanmıyordu | 3.0→3.0'da bile sessiz kayıp | İçe aktarıcı saklıyor; 3.0 writer XSD sırasında, CityJSON writer öznitelik olarak yazıyor |
| 3.0'ın `dateOfConstruction` / `dateOfDemolition`'ı 2.0 çıktısında kayboluyordu | Yapım/yıkım yılı gidiyordu | 2.0 writer tarihin yılını `yearOfConstruction` / `yearOfDemolition` yazıyor (yıl tarihten kesin çıkar) |

Bunlar `scripts/headless/test_export_semantics.py` ile regresyon setinde. Golden'lar (t11d sahneleri, CAC export
parmak izleri) yalnız bu eklemelerle güncellendi (t11d: 51 `gml:name` + 21 `relationToConstruction`, başka fark yok).

## Değerlendirme ölçütü (kullanıcı kararı, 2026-12-23)

Esas hedef **CityGML 3.0** (ve 3.0 pivotundan yazılan CityJSON). v2 ↔ v3 dönüşümünün kayıpsız olması bu eklentinin işi
değil; o 3DCityDB v5'in işi. Yukarıdaki düzeltmelerden v3 için önemli olanlar: `gml:name`, installation adları,
`relationToConstruction` (3.0→3.0 ve CityJSON'da sessiz kayıptı). `measuredHeight` 2.0→3.0 ve tarih 3.0→2.0 eşlemeleri
küçük olduğu için yapılmış olarak kalıyor, ama v2 ↔ v3 için yeni iş yapılmayacak.

## Kalan farklar

Bizim işimiz değil (v2 ↔ v3 dönüşümü, 3DCityDB v5 işi; dokunulmayacak):

- **TerrainIntersection** (`lod2/lod3TerrainIntersection`, 2.0 örneklerinde) içe ve dışa aktarmada kayboluyor.
- **2.0 `yearOfConstruction` → 3.0:** 3.0'da bu öğe yok; `bldg:yearOfConstruction` adlı generic attribute olarak kalıyor.
- **3.0 → 2.0 `relationToConstruction`:** 2.0'da karşılığı yok; yazılmıyor.

v3 tarafında açık kalan:

- **Karışık LoD:** LoD3 binada tek bir LoD2 yüzey (yapay fixture) 3.0 ve CityJSON çıktısında LoD3 oluyor. Gerçek
  veride görülmedi.
- **CityJSON çıktısı geometri olarak yalnız writer'ın kendi kontrolünden geçiyor.** CityDoctor CityJSON okumuyor;
  cjval / val3dity bu makinede kurulu değil.

## Tekrar çalıştırmak

```
EVAL_AUDIT_ARGS="<out_dir>" CITYDOCTOR_VALIDATE_SH=C:\digitalTwinEditors\tools\citydoctor\validate.cmd \
  bash scripts/headless/run_regression.sh <out> eval_export_audit.py
```
Sonuç `<out_dir>/audit.json`; her çıktı için XSD, geometri, CityDoctor ve semantik farklar.
