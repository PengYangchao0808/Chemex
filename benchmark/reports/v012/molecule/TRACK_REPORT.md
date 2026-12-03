# T3 — molecular structure recognition (completed)

200 real molecule images from OCSR-Benchmarks (2fdcdc59067a).

| Config | Samples | Valid SMILES | Connectivity exact | Stereo-aware exact | Invalid rate |
|---|---:|---:|---:|---:|---:|
| ACS | 80 | 80 | 0.9545 (63/66) | 0.7879 (52/66) | 0.0000 |
| CLEF | 60 | 59 | 0.8793 (51/58) | 0.7586 (44/58) | 0.0167 |
| JPO | 60 | 58 | 0.9000 (54/60) | 0.8333 (50/60) | 0.0333 |

Overall: connectivity **0.9130**, stereo **0.7935**, invalid SMILES **0.0150** on 184 matchable images (16 unparseable references excluded).

Stereo loss: 22 molecules are connectivity-correct but stereo-wrong.
