"""Start a strictly loopback read-only laboratory Modbus TCP server."""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ecm.drivers.simulation import ModbusSimulator


async def run(args):
    async with ModbusSimulator(host=args.host, port=args.port) as simulator:
        print(f'ECM 模拟 Modbus TCP：{simulator.host}:{simulator.port} / Unit ID 1（仅模拟数据）', flush=True)
        await asyncio.Event().wait()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=15020)
    try:
        asyncio.run(run(parser.parse_args()))
    except KeyboardInterrupt:
        pass
