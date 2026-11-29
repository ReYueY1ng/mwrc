#!/usr/bin/env python3
import struct
import sys


def read_sections(data):
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe : pe + 4] != b"PE\0\0":
        raise SystemExit("not a PE file")
    count = struct.unpack_from("<H", data, pe + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe + 20)[0]
    optional = pe + 24
    magic = struct.unpack_from("<H", data, optional)[0]
    base = optional + opt_size
    sections = []
    for i in range(count):
        off = base + i * 40
        vsize, va, rsize, roff = struct.unpack_from("<IIII", data, off + 8)
        sections.append((va, max(vsize, rsize), roff))
    return optional + (112 if magic == 0x20B else 96), sections


def rva_to_offset(sections, rva):
    for va, size, roff in sections:
        if va <= rva < va + size:
            return roff + (rva - va)
    raise SystemExit(f"rva 0x{rva:x} is outside every section")


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: gen_implib.py <dll> <out.def>")
    with open(sys.argv[1], "rb") as f:
        data = f.read()
    data_dir, sections = read_sections(data)
    export_rva = struct.unpack_from("<I", data, data_dir)[0]
    if not export_rva:
        raise SystemExit("dll has no export directory")
    export = rva_to_offset(sections, export_rva)
    func_count, name_count = struct.unpack_from("<II", data, export + 20)
    functions_rva, names_rva, ordinals_rva = struct.unpack_from("<III", data, export + 28)
    entries = []
    for i in range(name_count):
        name_rva = struct.unpack_from("<I", data, rva_to_offset(sections, names_rva) + 4 * i)[0]
        ordinal = struct.unpack_from("<H", data, rva_to_offset(sections, ordinals_rva) + 2 * i)[0]
        if ordinal >= func_count:
            continue
        func_off = rva_to_offset(sections, functions_rva) + 4 * ordinal
        target = struct.unpack_from("<I", data, func_off)[0]
        if not target:
            continue
        start = rva_to_offset(sections, name_rva)
        name = data[start:].split(b"\0", 1)[0].decode("ascii")
        entries.append((name, ordinal + 1))
    with open(sys.argv[2], "w", encoding="ascii") as out:
        out.write("LIBRARY lua51.dll\nEXPORTS\n")
        for name, ordinal in entries:
            out.write(f"  {name} @ {ordinal}\n")
    print(f"{len(entries)} exports -> {sys.argv[2]}")


if __name__ == "__main__":
    main()
