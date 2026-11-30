"""
Pemindai "Akumulasi" untuk IDX Screener.

Mencari jejak saham yang dikoleksi perlahan: harga bergerak menyamping (4 bulan terakhir),
tetapi volume bersih terus masuk.

Indikator (80 hari bursa terakhir, data harian 6 bulan Yahoo Finance):
  - OBV naik walau harga datar (divergensi), dalam satuan volume rata-rata harian
  - Garis A/D (Chaikin) naik dan CMF 60 hari positif
  - Rasio volume hari naik / hari turun > 1
  - Aliran asing bersih (data/asing_harian.csv dari BEI) sebagai nilai tambah
  - Higher low (low 25 hari > low sebelumnya) dan volatilitas menyempit
Saham dengan data janggal (banyak candle satu harga, hari tanpa volume, gap > 15%) dikeluarkan.

Kelompok:
  kuat      : harga menyamping + semua jejak positif + skor >= 1
  akumulasi : harga menyamping + semua jejak positif
  sudah naik: jejak positif tetapi harga sudah naik (> 30% dalam 6 bulan / tren 4 bulan > 15%)

Hasil: data/akumulasi.json
Jalankan:  python scripts/scan_akumulasi.py
           python scripts/scan_akumulasi.py --dari-pickle ohlc.pkl   (uji tanpa internet)
"""
import argparse
import csv
import datetime as dt
import json
import pathlib
import sys
import zoneinfo

import numpy as np
import pandas as pd

WIB = zoneinfo.ZoneInfo("Asia/Jakarta")
ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
HARGA_MIN, NILAI_MIN, NILAI_TIPIS = 50, 1e9, 5e9
W = 80


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def semesta():
    f = DATA / "latest.csv"
    kode = []
    if f.exists():
        with open(f, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                try:
                    if float(r["Penutupan"] or 0) >= HARGA_MIN and float(r.get("AvgNilai20") or 0) >= NILAI_MIN:
                        kode.append(r["Kode"].strip().upper())
                except ValueError:
                    pass
    simpan = DATA / "universe_akumulasi.txt"
    if len(kode) >= 150:
        simpan.write_text("\n".join(sorted(kode)), encoding="utf-8")
    elif simpan.exists():
        kode = simpan.read_text(encoding="utf-8").split()
        log(f"latest.csv tidak lengkap; memakai semesta tersimpan ({len(kode)} saham)")
    return sorted(set(kode))


def unduh(kode):
    import yfinance as yf
    out = {}
    tick = [k + ".JK" for k in kode]
    for i in range(0, len(tick), 50):
        part = tick[i:i + 50]
        df = yf.download(part, period="6mo", interval="1d", group_by="ticker",
                         auto_adjust=False, progress=False, threads=True)
        for t in part:
            try:
                s = df[t][["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
            except KeyError:
                continue
            s.columns = ["open", "high", "low", "close", "volume"]
            if len(s) >= 100:
                out[t[:-3]] = s.astype(float)
    return out


def slope(y):
    return float(np.polyfit(np.arange(len(y)), y, 1)[0])


def bulat(x):
    x = float(x)
    return int(round(x)) if abs(x) >= 100 else round(x, 2)


def ukur(kode, df):
    df = df.iloc[-120:]
    c, h, l, v = df.close, df.high, df.low, df.volume
    w = df.iloc[-W:]
    avgv = max(w.volume.mean(), 1)
    obv = (np.sign(c.diff().fillna(0)) * v).cumsum()
    rng = (h - l).replace(0, np.nan)
    mfm = (((c - l) - (h - c)) / rng).fillna(0)
    adl = (mfm * v).cumsum()
    up = v.iloc[-W:][c.diff().iloc[-W:] > 0].sum()
    dn = v.iloc[-W:][c.diff().iloc[-W:] < 0].sum()
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1) / c
    b_lo, b_hi = float(w.low.min()), float(w.high.max())
    return dict(
        kode=kode, tanggal=str(df.index[-1].date()), close=bulat(c.iloc[-1]),
        ret6=round((c.iloc[-1] / c.iloc[0] - 1) * 100, 1),
        ret20=round((c.iloc[-1] / c.iloc[-21] - 1) * 100, 1),
        tren80=round(slope(np.log(c.iloc[-W:].values)) * W * 100, 1),
        base_lo=bulat(b_lo), base_hi=bulat(b_hi),
        range80=round((b_hi / b_lo - 1) * 100, 1),
        pos=round((c.iloc[-1] - b_lo) / (b_hi - b_lo), 2) if b_hi > b_lo else 0.5,
        obv=round(slope(obv.iloc[-W:].values) * W / avgv, 1),
        adl=round(slope(adl.iloc[-W:].values) * W / avgv, 1),
        cmf60=round(float((mfm * v).iloc[-60:].sum() / max(v.iloc[-60:].sum(), 1)), 3),
        udr=round(float(up / dn), 2) if dn > 0 else None,
        vcp=round(float(tr.iloc[-20:].mean() / tr.iloc[-80:-20].mean()), 2),
        hl=bool(l.iloc[-25:].min() > l.iloc[-80:-25].min()),
        low25=bulat(l.iloc[-25:].min()),
        ma20=bulat(c.rolling(20).mean().iloc[-1]),
        nilai20=round(float((c * v).iloc[-20:].mean()) / 1e9, 1),
        vol_x=round(float(v.iloc[-1] / max(v.iloc[-21:-1].mean(), 1)), 2),
        flat=int((h == l).sum()), zero=int((v == 0).sum()),
        gap15=int((abs(df.open / c.shift() - 1) > 0.15).sum()),
    )


def asing():
    """Aliran asing dari data/asing_harian.csv (≤80 hari terakhir per saham)."""
    f = DATA / "asing_harian.csv"
    if not f.exists():
        return pd.DataFrame()
    a = pd.read_csv(f, dtype={"tanggal": str})
    a = a[a.tanggal.isin(sorted(a.tanggal.unique())[-W:])].copy()
    a["net"] = (a.fb_lbr - a.fs_lbr) * a.close
    tg20 = sorted(a.tanggal.unique())[-20:]
    g = a.groupby("kode")
    out = pd.DataFrame({
        "asing_hari": g.size(),
        "asing_net": g.net.sum() / 1e9,                                   # Rp miliar
        "asing_pct": g.net.sum() / g.nilai.sum().replace(0, np.nan) * 100,  # % dari nilai transaksi
        "asing_beli": g.net.apply(lambda x: (x > 0).sum() / max((x != 0).sum(), 1)),
        "asing20": a[a.tanggal.isin(tg20)].groupby("kode").net.sum() / 1e9,
    })
    out.attrs["hari"] = int(a.tanggal.nunique())
    out.attrs["dari"] = min(a.tanggal) if len(a) else ""
    return out.round(3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dari-pickle")
    a = ap.parse_args()
    if a.dari_pickle:
        import pickle
        data = pickle.load(open(a.dari_pickle, "rb"))
    else:
        kode = semesta()
        if not kode:
            log("Semesta kosong."); sys.exit(1)
        log(f"Memindai akumulasi {len(kode)} saham...")
        data = unduh(kode)
    rows = []
    for k, df in sorted(data.items()):
        if len(df) < 100:
            continue
        try:
            rows.append(ukur(k, df))
        except Exception as e:  # noqa: BLE001
            log(f"{k}: {e}")
    r = pd.DataFrame(rows)
    if r.empty:
        log("Tidak ada hasil."); sys.exit(1)
    fa = asing()
    r = r.merge(fa, left_on="kode", right_index=True, how="left")
    for c in ["asing_hari", "asing_net", "asing_pct", "asing_beli", "asing20"]:
        if c not in r:
            r[c] = np.nan
    r["udr_"] = r.udr.fillna(1.0)
    z = lambda s: (s - s.mean()) / (s.std() or 1)  # noqa: E731
    r["skor"] = (0.35 * z(r.obv.clip(-40, 40)) + 0.2 * z(r.adl.clip(-40, 40)) + 0.2 * z(r.cmf60)
                 + 0.15 * z(r.udr_.clip(0, 3)) + 0.1 * r.hl.astype(float) + 0.05 * z(-r.vcp.clip(0, 2))
                  # aliran asing (bila riwayat ≥ 20 hari): nilai tambah bila asing ikut menampung
                  + 0.15 * z(r.asing_pct.clip(-30, 30)).where(r.asing_hari >= 20, 0).fillna(0)).round(2)
    bersih = (r.flat <= 3) & (r.zero <= 1) & (r.gap15 <= 1)
    datar = r.tren80.between(-15, 15) & (r.range80 <= 70) & (r.ret20 < 25)
    jejak = (r.obv > 0) & (r.adl > 0) & (r.cmf60 > 0) & (r.udr_ > 1.05)
    naik = (r.ret6 > 30) | (r.tren80 > 15)
    r["kelompok"] = None
    r.loc[bersih & datar & jejak, "kelompok"] = "akumulasi"
    r.loc[bersih & datar & jejak & (r.skor >= 1), "kelompok"] = "kuat"
    r.loc[bersih & jejak & ~datar & naik, "kelompok"] = "sudah naik"
    r["tipis"] = r.nilai20 < NILAI_TIPIS / 1e9

    def f(v):
        v = float(v)
        return f"{int(round(v)):,}".replace(",", ".") if v >= 100 else f"{v:g}"

    def pemicu(x):
        if x.kelompok == "sudah naik":
            return "Sudah dalam fase naik; tunggu koreksi sehat, jangan kejar"
        return f"Tutup di atas {f(x.base_hi)} (atap range) dengan volume ≥1,5x"

    def invalid(x):
        return f"Tutup di bawah {f(x.low25)} (low 25 hari)" if x.hl else f"Tutup di bawah {f(x.base_lo)} (dasar range)"

    pilih = r[r.kelompok.notna()].copy()
    pilih["pemicu"] = pilih.apply(pemicu, axis=1)
    pilih["invalid"] = pilih.apply(invalid, axis=1)
    urut = {"kuat": 0, "akumulasi": 1, "sudah naik": 2}
    pilih["_u"] = pilih.kelompok.map(urut)
    pilih = pilih.sort_values(["_u", "skor"], ascending=[True, False])
    kol = ["kode", "kelompok", "skor", "close", "ret6", "ret20", "tren80", "base_lo", "base_hi", "range80", "pos",
           "obv", "adl", "cmf60", "udr", "vcp", "hl", "low25", "ma20", "nilai20", "vol_x", "tipis",
           "asing_hari", "asing_net", "asing_pct", "asing_beli", "asing20", "pemicu", "invalid"]
    items = json.loads(pilih[kol].to_json(orient="records", force_ascii=False))
    out = {
        "diperbarui": dt.datetime.now(WIB).strftime("%d-%m-%Y %H:%M WIB"),
        "tanggal_data": str(r.tanggal.max()),
        "semesta": int(len(r)),
        "data_bersih": int(bersih.sum()),
        "jumlah": {k: int((pilih.kelompok == k).sum()) for k in urut},
        "metode": "80 hari bursa terakhir: harga menyamping (tren −15%..+15%, range ≤70%) tetapi OBV & garis A/D naik, "
                  "CMF 60 hari > 0, volume hari naik > hari turun; nilai tambah untuk higher low & volatilitas menyempit. "
                  "Aliran asing bersih (BEI) menambah skor bila asing ikut menampung. "
                  "Saham dengan banyak candle satu harga, hari tanpa volume, atau gap >15% dikeluarkan.",
        "asing": {"hari": fa.attrs.get("hari", 0), "dari": fa.attrs.get("dari", "")} if len(fa) else None,
        "items": items,
    }
    DATA.mkdir(exist_ok=True)
    (DATA / "akumulasi.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"OK akumulasi.json: {out['jumlah']} dari {len(r)} saham (data {out['tanggal_data']})")


if __name__ == "__main__":
    main()
