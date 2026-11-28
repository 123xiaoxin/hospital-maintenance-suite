"""Ethernet frame extraction for the standalone offline research utility."""


def ethernet_ipv4(packet):
    if len(packet) < 14:
        return None
    typ = int.from_bytes(packet[12:14], 'big')
    pos = 14
    while typ in (0x8100, 0x88a8, 0x9100):
        if len(packet) < pos + 4:
            return None
        typ = int.from_bytes(packet[pos + 2:pos + 4], 'big')
        pos += 4
    return packet[pos:] if typ == 0x0800 else None
