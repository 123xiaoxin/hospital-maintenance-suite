import definitions from './unit-points.json' with { type: 'json' };

export function defaultPoints(type = 'water', connection = 'unknown') {
  const hasCooling = type === 'water' || type === 'dx';
  const dampers = Object.entries(definitions.dampers)
    .filter(([branch]) => connection === 'mixed' || connection === branch)
    .map(([, damper]) => damper);
  if (!hasCooling && !dampers.length) return [];
  const cooling = hasCooling ? definitions[type] : [];
  return [...definitions.shared, ...dampers, ...cooling].map(point => ({
    ...point, status: 'uninspected', note: ''
  }));
}
