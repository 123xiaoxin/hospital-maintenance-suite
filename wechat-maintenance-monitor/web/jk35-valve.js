// Fictional terminal identifiers for the offline schematic.
export const valveCircuits = [
  {id: 'open', label: '水阀开大', plc: 'DO-A', wire: '101', strip: 'TB-DEMO', terminal: '1', actuatorTerminal: '3'},
  {id: 'close', label: '水阀关小', plc: 'DO-B', wire: '102', strip: 'TB-DEMO', terminal: '2', actuatorTerminal: '2'}
];

export const valveCommon = {wire: 'COM', strip: 'TB-DEMO', terminal: '3', actuatorTerminal: '1'};
