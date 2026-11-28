"""Load repeatable simulated fixtures into a separate demo database by default."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ecm.collector import Collector
from ecm.discovery.engine import Engine
from ecm.honeywell.simulation import SiteRuntime
from ecm.storage import Store
from ecm.topology import Topology


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', default=str(ROOT / 'data/demo-multivendor.sqlite3'))
    parser.add_argument('--scenario', choices=['both', 'honeywell', 'siemens'], default='both')
    args = parser.parse_args()
    path = Path(args.db).resolve()
    sources, results = [], []
    with Store(path) as store:
        for scenario in (['honeywell', 'siemens'] if args.scenario == 'both' else [args.scenario]):
            site = scenario + '-demo'
            batch = Topology(store).save_discovery(Engine().run('simulation_' + scenario, {'site_id': site}))
            result = Topology(store).adopt_batch(batch['batch_id'], {'confirm_relationships': True})
            for identifier in result['source_ids']:
                source = store.source(identifier)
                if source['config'].get('simulation') is not True or source['driver_id'] != 'simulation_site':
                    raise ValueError('Only isolated simulation sources may be enabled')
                store.save_source(dict(source, enabled=True, authorized=True))
            SiteRuntime(path).start(site)
            sources.extend(result['source_ids'])
            results.append({'scenario': scenario, 'adoption': result})
    collector = Collector(path)
    try:
        collector.run_once(source_ids=set(sources))
    finally:
        collector.stop()
    with Store(path) as store:
        report = {'database': str(path), 'scenarios': results, 'summary': store.summary(),
                  'integrity': store.integrity(), 'data_origin': 'SIMULATED',
                  'semantic_status': 'UNVERIFIED', 'industrial_connections': 0}
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
