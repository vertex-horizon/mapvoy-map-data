#!/usr/bin/env python3
"""adsb.lol 一天的真实航迹 → 渲染用二进制（2026-11-21 起空管长片；schema charted.tracks/1）。只用标准库。

数据：adsb.lol globe_history（github.com/adsblol/globe_history_2026），ODbL 1.0；每天一个 GitHub release，
分卷 .tar.aa / .tar.ab（合计 3.5–3.8 GB），内含 traces/<hex 末两位>/trace_full_<icao>.json（gzip 的 readsb 轨迹）。
只画聚合航迹，不标私机机号 / 呼号；衍生数据按 ODbL 公开。

为什么流式：原始包约 3.5 GB，不落盘——HTTP 流按顺序拼两卷，
tarfile 流模式逐个成员解压解析，只把筛选、重采样后的数组留在内存，最后写一份几十到一百多 MB 的成品。
中途失败只能重下（约 3.5 GB 网络流量），所以先用 --limit 小样试跑。

输出（不含任何 ICAO hex、注册号、呼号、机主——匿名化；只留类别）：
  <out>.json  元数据：来源 release、许可与声明原文、日期 t0（UTC epoch 秒）、统计、各数组在 .bin 里的字节偏移
  <out>.bin   小端连续数组（各块 4 字节对齐）：
     trackStart Uint32[nTracks+1]  每条航迹在采样数组里的起点（最后一项 = nSamples）
     trackClass Uint8[nTracks]     0 航司（呼号 = 3 字母 + 数字）· 1 其他固定翼 · 2 直升机 · 3 军方
     lon, lat   Float32[n]         度
     alt        Float32[n]         米（气压高度；地面 = 0，见 flags）
     t          Float32[n]         距 t0 的秒（当天 UTC 0 点；跨日的采样会是负数或 > 86400）
     flags      Uint8[n]           bit0 在地面 · bit1 本段起点（与上一采样间隔 > gap，渲染时不连线）
     gs         Float32[n]         地速（节；缺失为 NaN）——2026-11-25 加，判离地 / 接地用（空地标志在约 80 kt 就翻，不可靠）
重采样：同一航迹相邻保留点至少间隔 --step 秒（默认 20 s），地面 / 空中切换点必留；间隔 > --gap（默认 600 s）断开。
  --hires-bbox W S E N 内改用 --hires-step（默认 2 s）：机场近景的滑行、起降要密采样，全国尺度不需要。
用法：
  python3 geo/adsb_day.py --date 2026-11-13 --out data/adsb-2026-11-13-na \
      [--bbox -135 15 -50 60] [--step 20] [--gap 600] [--next-hours 6] [--limit 2000] [--local <已下载的 .tar.aa> <.tar.ab>]
"""
import argparse, array, gzip, io, json, math, pathlib, re, sys, tarfile, time, urllib.request

REL = 'https://github.com/adsblol/globe_history_2026/releases/download/{tag}/{tag}.tar.{part}'
NOTICE_SHORT = 'Flight tracks: contains information from adsb.lol globe_history (github.com/adsblol/globe_history_2026), made available under the Open Database License (ODbL).'
AIRLINE = re.compile(r'^[A-Z]{3}\d')


class Concat(io.RawIOBase):
    """把多个顺序流（分卷）拼成一个只读流，供 tarfile 'r|' 流模式读"""
    def __init__(self, opens): self.opens, self.cur, self.read_bytes = list(opens), None, 0
    def readable(self): return True
    def readinto(self, b):
        while True:
            if self.cur is None:
                if not self.opens: return 0
                self.cur = self.opens.pop(0)()
            n = self.cur.readinto(b) if hasattr(self.cur, 'readinto') else None
            if n is None:
                data = self.cur.read(len(b)); n = len(data); b[:n] = data
            if n: self.read_bytes += n; return n
            self.cur.close(); self.cur = None


def opener_url(url):
    def f():
        req = urllib.request.Request(url, headers={'User-Agent': 'mapvoy-map-data/1.0'})
        return urllib.request.urlopen(req, timeout=120)
    return f


def classify(d, trace):
    desc = (d.get('desc') or '').upper(); t = (d.get('t') or '').upper()
    if (d.get('dbFlags') or 0) & 1: return 3
    if 'HELICOPTER' in desc or t.startswith(('EC', 'AS3', 'R44', 'R22', 'B06', 'B407', 'S76', 'A109', 'H60')): return 2
    for s in trace:
        ex = s[8] if len(s) > 8 else None
        if isinstance(ex, dict) and ex.get('flight'):
            return 0 if AIRLINE.match(ex['flight'].strip()) else 1
    return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True); ap.add_argument('--out', required=True)
    ap.add_argument('--bbox', type=float, nargs=4, default=[-135, 15, -50, 60], metavar=('W', 'S', 'E', 'N'))
    ap.add_argument('--step', type=float, default=20); ap.add_argument('--gap', type=float, default=600)
    ap.add_argument('--limit', type=int, default=0, help='只解析前 N 个航迹文件（试跑）')
    ap.add_argument('--local', nargs='+'); ap.add_argument('--tag')
    ap.add_argument('--next-hours', type=float, default=0, help='再接次日 UTC 前 N 小时（美东整天建议 6）')
    ap.add_argument('--hires-bbox', type=float, nargs=4, metavar=('W', 'S', 'E', 'N')); ap.add_argument('--hires-step', type=float, default=2)
    a = ap.parse_args()
    tag = a.tag or f"v{a.date.replace('-', '.')}-planes-readsb-prod-0"
    passes = []   # (流, 只留 t ≤ tmax 的采样)
    if a.local: passes.append((Concat([(lambda p=p: open(p, 'rb')) for p in a.local]), None)); where = list(a.local)
    else:
        urls = [REL.format(tag=tag, part=p) for p in ('aa', 'ab')]
        passes.append((Concat([opener_url(u) for u in urls]), None)); where = urls
    if a.next_hours:   # 美东一整天跨两个 UTC 日：再流一遍次日 release，只留次日 UTC 0 点后 next_hours 小时（t 从主日 0 点连续算，> 86400）
        nd = time.strftime('%Y.%m.%d', time.gmtime(time.mktime(time.strptime(a.date, '%Y-%m-%d')) + 86400 + 43200))
        ntag = f"v{nd}-planes-readsb-prod-0"; nurls = [REL.format(tag=ntag, part=p) for p in ('aa', 'ab')]
        passes.append((Concat([opener_url(u) for u in nurls]), 86400 + a.next_hours * 3600)); where += nurls
    W, S, E, N = a.bbox
    start, cls = array.array('I', [0]), array.array('B')
    lon, lat, alt, tt, flg, gsa = array.array('f'), array.array('f'), array.array('f'), array.array('f'), array.array('B'), array.array('f')
    HB = a.hires_bbox
    t0 = None; nfiles = nkept = files_total = 0; counts = [0, 0, 0, 0]; tstart = time.time()
    for src, tmax in passes:
      nfiles = 0
      with tarfile.open(fileobj=io.BufferedReader(src, 1 << 20), mode='r|') as tf:
        for m in tf:
            if not m.isfile() or '/trace_full_' not in m.name: continue
            nfiles += 1
            raw = tf.extractfile(m).read()
            try: d = json.loads(gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw)
            except Exception: continue
            ts = float(d.get('timestamp', 0)); t0 = t0 or ts
            tr = d.get('trace') or []
            c = None; last_t = None; last_g = None; n_before = len(lon)
            for s in tr:
                la, lo = s[1], s[2]
                if la is None or lo is None or not (W <= lo <= E and S <= la <= N): last_t = None; continue
                ground = s[3] == 'ground'
                am = 0.0 if ground else (float(s[3]) * 0.3048 if isinstance(s[3], (int, float)) else None)
                if am is None: continue
                t = ts + s[0] - t0
                if tmax is not None and t > tmax: break
                newseg = last_t is None or t - last_t > a.gap
                step = a.hires_step if HB and HB[0] <= lo <= HB[2] and HB[1] <= la <= HB[3] else a.step
                if not newseg and t - last_t < step and ground == last_g: continue
                if c is None: c = classify(d, tr)
                if newseg and len(lon) > n_before:          # 断开：前一段收尾成一条航迹
                    if len(lon) - start[-1] >= 3: start.append(len(lon)); cls.append(c); counts[c] += 1
                    else: del lon[start[-1]:]; del lat[start[-1]:]; del alt[start[-1]:]; del tt[start[-1]:]; del flg[start[-1]:]; del gsa[start[-1]:]
                lon.append(lo); lat.append(la); alt.append(am); tt.append(t); flg.append((1 if ground else 0) | (2 if newseg else 0))
                gsa.append(float(s[4]) if isinstance(s[4], (int, float)) else float('nan'))
                last_t, last_g = t, ground
            if len(lon) > start[-1]:
                if len(lon) - start[-1] >= 3: start.append(len(lon)); cls.append(c); counts[c] += 1; nkept += 1
                else: del lon[start[-1]:]; del lat[start[-1]:]; del alt[start[-1]:]; del tt[start[-1]:]; del flg[start[-1]:]; del gsa[start[-1]:]
            if nfiles % 2000 == 0:
                print(f"  {nfiles} 文件 · {len(start) - 1} 航迹 · {len(lon):,} 采样 · 已读 {src.read_bytes / 1e9:.2f} GB · {time.time() - tstart:.0f}s", flush=True)
            if a.limit and nfiles >= a.limit: break
      files_total += nfiles
    out = pathlib.Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    blocks, off, buf = {}, 0, bytearray()
    for name, arr, kind in [('trackStart', start, 'Uint32'), ('trackClass', cls, 'Uint8'), ('lon', lon, 'Float32'), ('lat', lat, 'Float32'),
                            ('alt', alt, 'Float32'), ('t', tt, 'Float32'), ('gs', gsa, 'Float32'), ('flags', flg, 'Uint8')]:
        b = arr.tobytes(); blocks[name] = {'type': kind, 'offset': len(buf), 'length': len(arr)}
        buf += b; buf += b'\0' * (-len(buf) % 4)
    out.with_suffix('.bin').write_bytes(buf)
    meta = {'schema': 'charted.tracks/1', 'source': 'adsb.lol globe_history_2026', 'release': tag, 'inputs': where,
            'license': 'ODbL-1.0', 'license_url': 'https://opendatacommons.org/licenses/odbl/1-0/', 'notice': NOTICE_SHORT,
            'privacy': 'anonymized: no ICAO hex, registration, callsign or owner retained; class only',
            'date': a.date, 't0': t0, 'bbox': a.bbox, 'step_s': a.step, 'gap_s': a.gap, 'hires_bbox': a.hires_bbox, 'hires_step_s': a.hires_step, 'files_read': files_total, 'next_hours': a.next_hours, 'limited': bool(a.limit),
            'nTracks': len(start) - 1, 'nSamples': len(lon), 'classes': ['airline', 'other-fixed-wing', 'helicopter', 'military'],
            'class_counts': counts, 'blocks': blocks, 'bytes': len(buf), 'generated': time.strftime('%Y-%m-%d %H:%M:%S'),
            'tool': 'Scripts/Marketing/soft_lab/geo/adsb_day.py'}
    out.with_suffix('.json').write_text(json.dumps(meta, indent=1))
    print(f"{out}.bin · {meta['nTracks']:,} 航迹 · {meta['nSamples']:,} 采样 · {len(buf) / 1e6:.1f} MB · 读 {sum(p[0].read_bytes for p in passes) / 1e9:.2f} GB · {time.time() - tstart:.0f}s")


if __name__ == '__main__':
    main()
