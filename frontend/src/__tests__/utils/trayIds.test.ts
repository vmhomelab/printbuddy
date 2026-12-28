import { describe, expect, it } from 'vitest';
import {
  ams3hSlotOf,
  ams3pSlotOf,
  externalSlotIndex,
  externalTrayId,
  isAms3hUnit,
  isAms3pUnit,
  isH3cModel,
  isP3cModel,
  isRackAmsUnit,
  isRackPrinterModel,
  rackExternalLabel,
  rackSlotCount,
} from '../../utils/trayIds';
import { formatSlotLabel, formatSlicerToolLabel, getAmsLabel, getGlobalTrayId, isSnapmakerU1Unit } from '../../utils/amsHelpers';
import { getPrinterImage } from '../../utils/printer';
import { mapModelCode } from '../../utils/printerModels';
import { getMaintenanceWikiUrl } from '../../utils/maintenanceWikiUrls';

describe('H3C tray numbering', () => {
  it('numbers the AMS 3H as 28 + slot', () => {
    expect(getGlobalTrayId(32, 0, false)).toBe(28);
    expect(getGlobalTrayId(32, 8, false)).toBe(36);
    expect(ams3hSlotOf(31)).toBe(3);
    expect(ams3hSlotOf(37)).toBeNull();
  });

  it('keeps the numbering of every other unit', () => {
    expect(getGlobalTrayId(0, 3, false)).toBe(3);
    expect(getGlobalTrayId(1, 2, false)).toBe(6);
    expect(getGlobalTrayId(128, 0, false)).toBe(128);
    expect(getGlobalTrayId(255, 0, true)).toBe(254);
    expect(getGlobalTrayId(255, 1, true)).toBe(255);
  });

  it('maps the per-hotend external inputs', () => {
    expect(externalTrayId(2)).toBe(247);
    expect(externalTrayId(8)).toBe(253);
    expect(externalSlotIndex(247)).toBe(2);
    expect(externalSlotIndex(254)).toBe(0);
    expect(externalSlotIndex(255)).toBe(1);
    expect(getGlobalTrayId(255, 4, true)).toBe(249);
    expect(rackExternalLabel(255)).toBe('Ext-1');
    expect(rackExternalLabel(247)).toBe('Ext-9');
  });

  it('labels AMS 3H slots and inputs', () => {
    expect(formatSlotLabel(32, 4, false, false)).toBe('3H-5');
    expect(formatSlotLabel(255, 2, false, true)).toBe('Ext-9');
    expect(formatSlotLabel(255, 0, false, true)).toBe('Ext');
    expect(formatSlotLabel(1, 0, false, false)).toBe('B1');
    expect(formatSlotLabel(0, 0, false, false, 'snapmaker_u1')).toBe('T0');
    expect(formatSlotLabel(0, 3, false, false, 'snapmaker_u1')).toBe('T3');
    expect(formatSlotLabel(0, 0, false, false)).toBe('A1');
    expect(formatSlicerToolLabel(1)).toBe('T0');
    expect(formatSlicerToolLabel(4)).toBe('T3');
    expect(isSnapmakerU1Unit({ module_type: 'snapmaker_u1' })).toBe(true);
    expect(isSnapmakerU1Unit({ name: 'Snapmaker U1 Feeders', module_type: '' })).toBe(true);
    expect(isSnapmakerU1Unit({ module_type: 'ams' })).toBe(false);
  });

  it('recognises the AMS 3H unit and the H3C model', () => {
    expect(isAms3hUnit({ id: 32, ams_type: 6, tray: [] })).toBe(true);
    expect(isAms3hUnit({ id: 32, tray: new Array(9).fill({}) })).toBe(true);
    expect(isAms3hUnit({ id: 0, ams_type: 1, tray: new Array(4).fill({}) })).toBe(false);
    expect(isH3cModel('H3C')).toBe(true);
    expect(isH3cModel('N10')).toBe(true);
    expect(isH3cModel('H2C')).toBe(false);
    expect(mapModelCode('N10')).toBe('H3C');
  });

  it('links the H3C belt-tension guide', () => {
    expect(getMaintenanceWikiUrl('Check Belt Tension', 'H3C')).toBe(
      'https://wiki.bambulab.com/en/h3c/maintenance/belt_tension',
    );
  });
});

describe('P3C tray numbering (AMS 3P, #90)', () => {
  it('numbers the AMS 3P as 37 + slot', () => {
    expect(getGlobalTrayId(33, 0, false)).toBe(37);
    expect(getGlobalTrayId(33, 6, false)).toBe(43);
    expect(ams3pSlotOf(40)).toBe(3);
    expect(ams3pSlotOf(43)).toBe(6);
    // Past the seventh slot, and the AMS 3H's range, are not AMS 3P slots.
    expect(ams3pSlotOf(44)).toBeNull();
    expect(ams3pSlotOf(36)).toBeNull();
    expect(ams3hSlotOf(37)).toBeNull();
  });

  it('keeps the AMS 3H and every other unit unchanged', () => {
    expect(getGlobalTrayId(32, 8, false)).toBe(36);
    expect(getGlobalTrayId(1, 2, false)).toBe(6);
    expect(getGlobalTrayId(255, 4, true)).toBe(249);
  });

  it('labels the unit and its slots', () => {
    expect(getAmsLabel(33)).toBe('AMS 3P');
    expect(getAmsLabel(32)).toBe('AMS 3H');
    expect(formatSlotLabel(33, 4, false, false)).toBe('3P-5');
    expect(formatSlotLabel(32, 4, false, false)).toBe('3H-5');
    // The P3C's seven external inputs are 249-255 (Ext-7 ... Ext-1).
    expect(rackExternalLabel(249)).toBe('Ext-7');
    expect(rackExternalLabel(255)).toBe('Ext-1');
  });

  it('tells the AMS 3P from the AMS 3H and a regular AMS', () => {
    expect(isAms3pUnit({ id: 33, ams_type: 7, tray: [] })).toBe(true);
    expect(isAms3pUnit({ id: 9, module_type: 'n11a' })).toBe(true);
    expect(isAms3pUnit({ id: 33, tray: new Array(7).fill({}) })).toBe(true);
    expect(isAms3pUnit({ id: 32, ams_type: 6, tray: new Array(9).fill({}) })).toBe(false);
    expect(isAms3pUnit({ id: 0, ams_type: 1, tray: new Array(4).fill({}) })).toBe(false);
    expect(isAms3pUnit(null)).toBe(false);
    expect(isAms3hUnit({ id: 33, ams_type: 7, tray: new Array(7).fill({}) })).toBe(false);
  });

  it('gives each rack AMS its own slot count', () => {
    expect(rackSlotCount({ id: 32, ams_type: 6 })).toBe(9);
    expect(rackSlotCount({ id: 33, ams_type: 7 })).toBe(7);
    expect(rackSlotCount({ id: 0, ams_type: 1 })).toBe(0);
    expect(isRackAmsUnit({ id: 33, ams_type: 7 })).toBe(true);
    expect(isRackAmsUnit({ id: 32, ams_type: 6 })).toBe(true);
    expect(isRackAmsUnit({ id: 1, ams_type: 1 })).toBe(false);
  });

  it('recognises the P3C model and its code', () => {
    expect(isP3cModel('P3C')).toBe(true);
    expect(isP3cModel('N11')).toBe(true);
    expect(isP3cModel('P2S')).toBe(false);
    expect(isH3cModel('P3C')).toBe(false);
    expect(isRackPrinterModel('P3C')).toBe(true);
    expect(isRackPrinterModel('H3C')).toBe(true);
    expect(isRackPrinterModel('X1C')).toBe(false);
    expect(mapModelCode('N11')).toBe('P3C');
  });

  it('shows the P3C render and links its maintenance pages', () => {
    expect(getPrinterImage('P3C')).toContain('/img/printers/p3c.png');
    expect(getPrinterImage('N11')).toContain('/img/printers/p3c.png');
    expect(getMaintenanceWikiUrl('Check Belt Tension', 'P3C')).toBe(
      'https://wiki.bambulab.com/en/p3c/maintenance/belt_tension',
    );
    expect(getMaintenanceWikiUrl('Lubricate Steel Rods', 'P3C')).toBe(
      'https://wiki.bambulab.com/en/p3c/maintenance/lubricate-x-y-z-axis',
    );
    // The P2S keeps its own pages.
    expect(getMaintenanceWikiUrl('Lubricate Steel Rods', 'P2S')).toBe(
      'https://wiki.bambulab.com/en/p2s/maintenance/lubricate-x-y-z-axis',
    );
  });
});
