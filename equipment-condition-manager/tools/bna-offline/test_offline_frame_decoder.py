"""Offline tests for stream boundary behavior; no socket or target access."""
import unittest

from offline_frame_decoder import decode, reassemble


class DecoderTests(unittest.TestCase):
    def setUp(self):
        self.data = b'\x02\x01\x00\x00' + b'\x02\x02\x04\x00abcd' + b'\x02\x02\x02\x00xy'

    def test_split_frames_across_segments_out_of_order(self):
        chunks = [(100, self.data[:3]), (103, self.data[3:9]), (109, self.data[9:])]
        data = reassemble([chunks[1], chunks[0], chunks[2]])
        self.assertEqual([f['length'] for f in decode(data, 'client')], [4, 8, 6])

    def test_coalesced_frames_in_single_segment(self):
        self.assertEqual([f['length'] for f in decode(reassemble([(55, self.data)]), 'client')], [4, 8, 6])

    def test_truncated_header_and_payload(self):
        for data in (b'\x02', b'\x02\x02\x04\x00ab'):
            with self.assertRaisesRegex(ValueError, 'truncated frame'):
                decode(data, 'client')

    def test_server_big_endian_and_maximum(self):
        data = b'\x01\x02\x00\x03abc' + b'\x01\x01\x00\x00'
        self.assertEqual([f['length'] for f in decode(data, 'server')], [7, 4])
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            decode(b'\x01\x02\xff\xff', 'server')

    def test_gap_and_conflicting_retransmission(self):
        with self.assertRaisesRegex(ValueError, 'sequence gap'):
            reassemble([(100, b'abc'), (104, b'ef')])
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            reassemble([(100, b'abc'), (101, b'x')])
        self.assertEqual(reassemble([(100, b'abc'), (101, b'bc')]), b'abc')

    def test_sequence_wrap(self):
        self.assertEqual(reassemble([(0xfffffffe, b'ab'), (0, b'cd')]), b'abcd')



if __name__ == '__main__':
    unittest.main()
