"""Optional CUDA screening experiment. Computes a bond-count upper bound, never a mapping.

python -B -m chemex.benchmarks.mcs_gpu [--gpu] [--native]
CUDA path requires cuda-bindings and NVRTC. No GPU dependency in the solver.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
import ctypes
import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
from rdkit import Chem

from chemex.benchmarks.mcs_infra import load_rows

KERNEL = b"""
extern "C" __global__ void bond_bound(const int* hist, const int* pairs, int *out,
                                      int n, int width) {
    int pair = (blockIdx.x * blockDim.x + threadIdx.x) / 32;
    if (pair >= n) return;
    int lane = threadIdx.x & 31;
    int a = pairs[2 * pair] * width;
    int b = pairs[2 * pair + 1] * width;
    int nshared = 0;
    for (int i = lane; i < width; i += 32) {
        int x = hist[a+i], y = hist[b+i];
        nshared += (x < y ? x : y);
    }
    for (int i = 16; i; i /= 2)
        nshared += __shfl_down_sync(0xffffffff, nshared, i);
    if (lane == 0) out[pair] = nshared;
}
"""


def labels(smiles):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        raise ValueError("requires concrete molecules")
    counts = Counter()
    order = {
        Chem.BondType.SINGLE: 1,
        Chem.BondType.AROMATIC: 1,
        Chem.BondType.DOUBLE: 2,
        Chem.BondType.TRIPLE: 3,
    }
    for b in mol.GetBonds():
        if b.GetBondType() not in order:
            raise ValueError("unsupported bond type")
        ends = sorted((b.GetBeginAtom().GetAtomicNum(), b.GetEndAtom().GetAtomicNum()))
        counts[(*ends, order[b.GetBondType()], b.IsInRing())] += 1
    return counts


def pack(pairs):
    ids = {s: i for i, s in enumerate(dict.fromkeys(x for pair in pairs for x in pair))}
    data = [labels(s) for s in ids]
    keys = sorted(set().union(*data))
    hist = np.array([[row[k] for k in keys] for row in data], dtype=np.int32)
    indexes = np.array([(ids[a], ids[b]) for a, b in pairs], dtype=np.int32)
    return hist, indexes


def cpu(hist, pairs):
    return np.minimum(hist[pairs[:, 0]], hist[pairs[:, 1]]).sum(axis=1, dtype=np.int32)


def native_runner(stack, hist):
    """Compile the optional Linux CPU baseline outside the checkout."""
    folder = stack.enter_context(TemporaryDirectory(prefix="chemex-bound-"))
    lib = Path(folder) / "bound.so"
    subprocess.run(
        [
            "g++",
            "-O3",
            "-march=native",
            "-fopenmp",
            "-fPIC",
            "-shared",
            str(Path(__file__).with_name("mcs_bound.cpp")),
            "-o",
            str(lib),
        ],
        check=True,
    )
    kernel = ctypes.CDLL(str(lib)).bond_bound
    kernel.argtypes = [ctypes.c_void_p] * 3 + [ctypes.c_int] * 3
    kernel.restype = None

    def run(pairs, threads):
        answer = np.empty(len(pairs), dtype=np.int32)
        kernel(
            hist.ctypes.data, pairs.ctypes.data, answer.ctypes.data, len(pairs), hist.shape[1], threads
        )
        return answer

    return run


def checked(call):
    code, *values = call
    if int(code):
        raise RuntimeError(str(code))
    return values[0] if values else None


def cuda_runner(stack, hist, max_pairs):
    from cuda.bindings import driver as d, nvrtc

    available = int(
        subprocess.check_output(
            ["nvidia-smi", "-i", "0", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            text=True,
            timeout=5,
        ).strip()
    )
    if available < 400:
        raise RuntimeError("insufficient free VRAM for experiment")
    program = checked(nvrtc.nvrtcCreateProgram(KERNEL, b"chemex.cu", 0, [], []))
    stack.callback(nvrtc.nvrtcDestroyProgram, program)
    checked(nvrtc.nvrtcCompileProgram(program, 1, [b"--gpu-architecture=compute_75"]))
    ptx = bytes(checked(nvrtc.nvrtcGetPTXSize(program)))
    checked(nvrtc.nvrtcGetPTX(program, ptx))
    checked(d.cuInit(0))
    dev = checked(d.cuDeviceGet(0))
    ctx = checked(d.cuDevicePrimaryCtxRetain(dev))
    stack.callback(d.cuDevicePrimaryCtxRelease, dev)
    checked(d.cuCtxPushCurrent(ctx))
    stack.callback(d.cuCtxPopCurrent)
    module = checked(d.cuModuleLoadData(ptx))
    stack.callback(d.cuModuleUnload, module)
    function = checked(d.cuModuleGetFunction(module, b"bond_bound"))
    total = hist.nbytes + max_pairs * 12
    free = checked(d.cuMemGetInfo())
    if total > 16 * 1024**2 or free - total < 128 * 1024**2:
        raise RuntimeError("CUDA screening memory budget exceeded")

    def alloc(n):
        ptr = checked(d.cuMemAlloc(n))
        stack.callback(d.cuMemFree, ptr)
        return ptr

    table = alloc(hist.nbytes)
    src = alloc(max_pairs * 8)
    dst = alloc(max_pairs * 4)

    def run(pairs):
        n = len(pairs)
        answer = np.empty(n, dtype=np.int32)
        checked(d.cuMemcpyHtoD(table, hist.ctypes.data, hist.nbytes))
        checked(d.cuMemcpyHtoD(src, pairs.ctypes.data, pairs.nbytes))
        args = (
            ctypes.c_uint64(int(table)),
            ctypes.c_uint64(int(src)),
            ctypes.c_uint64(int(dst)),
            ctypes.c_int(n),
            ctypes.c_int(hist.shape[1]),
        )
        pointers = (ctypes.c_void_p * len(args))(*(ctypes.addressof(a) for a in args))
        checked(
            d.cuLaunchKernel(
                function, (n + 3) // 4, 1, 1, 128, 1, 1, 0, 0, ctypes.addressof(pointers), 0
            )
        )
        checked(d.cuMemcpyDtoH(answer.ctypes.data, dst, answer.nbytes))
        return answer

    return run, dict(
        buffer_bytes=total, free_mib_before=available, free_mib_after_context=free // 1024**2
    )


def timed(fn, pairs, repetitions=7):
    result = fn(pairs)
    times = []
    for _ in range(repetitions):
        start = perf_counter()
        result = fn(pairs)
        times.append(1000 * (perf_counter() - start))
    return result, round(median(times), 4)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gpu", action="store_true")
    ap.add_argument(
        "--native", action="store_true", help="also compare Linux g++/OpenMP with 1 and 8 threads"
    )
    args = ap.parse_args()
    endpoints = [(a, b) for _, _, _, a, b in load_rows()]
    if not endpoints:
        ap.error("missing replay inputs")
    start = perf_counter()
    hist, pairs = pack(endpoints)
    report = dict(
        molecules=len(hist), labels=hist.shape[1], pack_ms=round(1000 * (perf_counter() - start), 3)
    )
    # Separately evaluate a retrieval workload on unordered pairs in this library.
    all_pairs = np.ascontiguousarray(
        np.array(np.triu_indices(min(1000, len(hist)), 1), dtype=np.int32).T
    )
    batches = [("reaction", pairs), ("retrieval", all_pairs)]
    with ExitStack() as stack:
        runner = None
        native = native_runner(stack, hist) if args.native else None
        if args.gpu:
            start = perf_counter()
            try:
                runner, report["device"] = cuda_runner(stack, hist, max(len(p) for _, p in batches))
                report["setup_ms"] = round(1000 * (perf_counter() - start), 3)
            except (ImportError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                report["gpu_unavailable"] = str(exc)
        for name, batch in batches:
            ref, ms = timed(lambda idx: cpu(hist, idx), batch)
            data = dict(pairs=len(batch), numpy_ms=ms, bounds_sum=int(ref.sum()))
            if native:
                for workers in (1, 8):
                    values, ms = timed(lambda idx, count=workers: native(idx, count), batch)
                    if not np.array_equal(ref, values):
                        raise AssertionError("NumPy and native bounds differ")
                    data[f"native_{workers}_ms"] = ms
                data["native_unequal"] = 0
            if runner:
                values, ms = timed(runner, batch)
                if not np.array_equal(ref, values):
                    raise AssertionError("CPU and GPU bounds differ")
                data.update(cuda_with_transfers_ms=ms, unequal=0)
            report[name] = data
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
