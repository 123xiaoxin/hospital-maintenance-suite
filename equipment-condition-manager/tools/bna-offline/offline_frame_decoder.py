#!/usr/bin/env python3
"""Parse a *captured* pcapng offline. Observed formats are hypotheses, not a protocol spec."""
import argparse
import hashlib
import ipaddress
import json
import struct
from pathlib import Path

from summarize_pcapng import ethernet_ipv4

MAX_BLOCK = 16 * 1024 * 1024
MAX_STREAM = 4 * 1024 * 1024
MAX_FRAME = 4096


def segments_from_pcap(path, client_ip, client_port, server_ip, server_port):
    """Return bytes from one explicitly identified IPv4 TCP connection, never opens sockets."""
    flows = {'client': [], 'server': []}
    interfaces = []
    endian = None
    with Path(path).open('rb') as fp:
        while True:
            h = fp.read(12)
            if not h:
                break
            if len(h) != 12:
                raise ValueError('truncated pcapng block header')
            if h[:4] == b'\x0a\x0d\x0d\x0a':
                endian = {b'\x4d\x3c\x2b\x1a': '<', b'\x1a\x2b\x3c\x4d': '>'}.get(h[8:12])
                if endian is None:
                    raise ValueError('unknown pcapng section endianness')
                interfaces = []
            if endian is None:
                raise ValueError('missing pcapng section')
            typ, size = struct.unpack(endian + 'II', h[:8])
            if size < 16 or size % 4 or size > MAX_BLOCK:
                raise ValueError(f'invalid or too large pcapng block: {size}')
            tail = fp.read(size - 12)
            if len(tail) != size - 12 or struct.unpack(endian + 'I', tail[-4:])[0] != size:
                raise ValueError('truncated or invalid pcapng block')
            b = h[8:] + tail[:-4]
            if typ == 1:
                if len(b) < 8:
                    raise ValueError('short interface description')
                interfaces.append(struct.unpack_from(endian + 'H', b)[0])
            if typ != 6:
                continue
            if len(b) < 20:
                raise ValueError('short enhanced packet block')
            iface, _, _, caplen, origlen = struct.unpack_from(endian + 'IIIII', b)
            if iface >= len(interfaces) or len(b) < 20 + caplen:
                raise ValueError('invalid packet interface or length')
            raw = b[20:20+caplen]
            link = interfaces[iface]
            ip = ethernet_ipv4(raw) if link == 1 else raw if link in (101, 228) else None
            if ip is None or len(ip) < 20 or ip[0] >> 4 != 4 or ip[9] != 6:
                continue
            ihl = (ip[0] & 15) * 4
            if ihl < 20 or len(ip) < ihl + 20:
                continue
            src = str(ipaddress.IPv4Address(ip[12:16]))
            dst = str(ipaddress.IPv4Address(ip[16:20]))
            if {src, dst} != {server_ip, client_ip}:
                continue
            if caplen < origlen:
                raise ValueError('target IP packet was capture-truncated')
            if int.from_bytes(ip[6:8], 'big') & 0x3fff:
                raise ValueError('fragmented IP packet: cannot safely decode')
            total = int.from_bytes(ip[2:4], 'big')
            if total > len(ip) or total < ihl + 20:
                raise ValueError('truncated target IP packet')
            tcp = ip[ihl:total]
            sport, dport, seq = struct.unpack_from('!HHI', tcp)
            direction = ('client' if (src, sport, dst, dport) == (client_ip, client_port, server_ip, server_port)
                         else 'server' if (src, sport, dst, dport) == (server_ip, server_port, client_ip, client_port)
                         else None)
            if direction is None:
                continue
            off = (tcp[12] >> 4) * 4
            if off < 20 or off > len(tcp):
                raise ValueError('invalid TCP header length')
            # SYN consumes sequence space before payload, if one exists.
            if tcp[13] & 0x02:
                seq = (seq + 1) & 0xffffffff
            if tcp[off:]:
                flows[direction].append((seq, tcp[off:]))
    return flows


def reassemble(segments):
    if not segments:
        raise ValueError('no payload segments for connection direction')
    ref = segments[0][0]
    entries = sorted(((((seq - ref) + 2**31) % 2**32 - 2**31), data) for seq, data in segments)
    start = entries[0][0]
    end = max(off + len(data) for off, data in entries)
    if end - start > MAX_STREAM:
        raise ValueError('stream too large or sequence wrap/connection ambiguity')
    out = bytearray(end - start)
    seen = bytearray(end - start)
    for off, data in entries:
        for i, val in enumerate(data):
            idx = off + i - start
            if seen[idx] and out[idx] != val:
                raise ValueError('conflicting TCP retransmission')
            out[idx] = val
            seen[idx] = 1
    if not all(seen):
        raise ValueError('TCP sequence gap within observed range')
    return bytes(out)


def decode(data, direction):
    if direction not in ('client', 'server'):
        raise ValueError('unknown direction')
    byteorder = 'little' if direction == 'client' else 'big'
    expected_first = 2 if direction == 'client' else 1
    pos = 0
    frames = []
    while pos < len(data):
        if len(data) - pos < 4:
            raise ValueError(f'truncated frame header at stream offset {pos}')
        if data[pos] != expected_first or data[pos+1] not in (1, 2):
            raise ValueError(f'unrecognized header at stream offset {pos}; capture may begin mid-frame')
        size = 4 + int.from_bytes(data[pos+2:pos+4], byteorder)
        if size > MAX_FRAME:
            raise ValueError(f'frame exceeds observed analysis limit at {pos}: {size}')
        if pos + size > len(data):
            raise ValueError(f'truncated frame at stream offset {pos}: need {size}, have {len(data)-pos}')
        frame = data[pos:pos+size]
        entry = {'offset': pos, 'length': size, 'header_hex': frame[:4].hex()}
        # The offsets below were observed only for these particular captured sizes.
        if (direction, size) == ('client', 64):
            nested, body = int.from_bytes(frame[40:42], 'little'), 42
        elif direction == 'server' and size in (74, 81):
            nested, body = int.from_bytes(frame[42:44], 'big'), 44
        else:
            nested = body = None
        if body is not None:
            entry['candidate_inner'] = {'offset': body, 'declared_length': nested,
                                        'remaining_bytes': size-body,
                                        'length_matches': nested == size-body}
        frames.append(entry)
        pos += size
    return frames


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('pcapng', type=Path)
    ap.add_argument('--client-ip', type=ipaddress.IPv4Address, required=True)
    ap.add_argument('--server-ip', type=ipaddress.IPv4Address, required=True)
    ap.add_argument('--client-port', type=int, required=True)
    ap.add_argument('--server-port', type=int, required=True)
    ap.add_argument('--output', type=Path, help='write a new JSON file; never overwrite')
    args = ap.parse_args()
    flows = segments_from_pcap(args.pcapng, str(args.client_ip), args.client_port, str(args.server_ip), args.server_port)
    out = {'source': str(args.pcapng), 'sha256': hashlib.sha256(args.pcapng.read_bytes()).hexdigest(),
           'interpretation': 'candidate boundaries for this capture, not confirmed protocol semantics', 'directions': {}}
    for name, segs in flows.items():
        data = reassemble(segs)
        frames = decode(data, name)
        out['directions'][name] = {'segments': len(segs), 'stream_bytes': len(data), 'frame_count': len(frames), 'frames': frames}
    rendered = json.dumps(out, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(rendered + '\n')
    else:
        print(rendered)


if __name__ == '__main__':
    main()
