import numpy as np
z = np.load('/tmp/claude-0/s/731705863877/scratchpad/speed/out/events.npz')
OFF = np.arange(-300, 301, 10); tk, md, cb, build = z['tk'], z['md'], z['cb'], z['build']
ix = lambda o: int((o + 300) // 10)
cbpre = cb[:, ix(-20)] - cb[:, ix(-150)]          # Coinbase signed move, -150..-20 ms, bp
cbpre = np.where(np.isfinite(cbpre), cbpre, 0.0)
def show(name, m):
    print(f'\n{name}: {m.sum()} signals ({m.mean():.0%})')
    print('  ms      ' + ' '.join(f'{o:>5d}' for o in OFF if -120 <= o <= 120 and o % 20 == 0))
    for lab, a, f in (('takeable', tk, '{:>5.0%}'), ('PM mid c', md, '{:>5.2f}'), ('coinb bp', cb, '{:>5.2f}')):
        print(f'  {lab:8s}' + ' '.join(f.format(np.nanmean(np.where(m[:, None], a, np.nan)[:, max(q - 0, 0):q + 2])) for q in [ix(o) for o in OFF if -120 <= o <= 120 and o % 20 == 0]))
show('ALL', np.ones(len(build), bool))
us = cbpre >= 0.3
show('Coinbase moved first (>=0.3 bp our way in -150..-20 ms)', us)
show('Coinbase flat or against before the trade', ~us)
for lo, hi in ((0, 0.5), (0.5, 15), (15, 60)):
    show(f'Binance-led, build {lo}-{hi} ms', ~us & (build >= lo) & (build < hi))
# share of takeable quotes still there, relative to the -100 ms level, Binance-led single sweeps, fine steps
m = ~us & (build < 0.5)
print('\nBinance-led, single-sweep (build 0): takeable share by 10 ms step')
print(' '.join(f'{o}:{np.nanmean(tk[m][:, ix(o)]):.0%}' for o in range(-40, 121, 10)))
m = ~us & (build >= 15)
print('Binance-led, slow build (>=15 ms): takeable share by 10 ms step')
print(' '.join(f'{o}:{np.nanmean(tk[m][:, ix(o)]):.0%}' for o in range(-40, 121, 10)))
