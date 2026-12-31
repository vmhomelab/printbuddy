/**
 * Rack-printer tray numbering (H3C ported from upstream 1.3.1, #3442; the P3C
 * added with #90 / upstream #3737; mirrors backend/app/utils/tray_ids.py).
 *
 * The H3C's AMS 3H is one unit (id 32, AMS type 6) with nine slots, numbered
 * 28 + slot as in Bambu Studio. The P3C's AMS 3P is one unit (id 33, AMS type
 * 7) with seven slots, 37 + slot. Each hotend of the rack also has its own
 * external input, vir_slot 247-255 (the P3C's seven are 249-255), stored as
 * (255, 0-8): 0 = 254, 1 = 255, 2-8 = 247-253. Input v feeds hotend 255 - v,
 * shown as "Ext-n".
 *
 * Units 32 / 33 and the inputs 247-253 exist only on a rack printer, so these
 * helpers are the rack branch of the usual `ams_id * 4 + slot` arithmetic and
 * change nothing for any other printer.
 */

export const AMS3H_UNIT_ID = 32;
export const AMS3H_TYPE = 6;
export const AMS3H_TRAY_BASE = 28;
export const AMS3P_UNIT_ID = 33;
export const AMS3P_TYPE = 7;
export const AMS3P_TRAY_BASE = 37;
/** The most slots any rack AMS has (the AMS 3H's nine). */
export const RACK_SLOT_COUNT = 9;
/** The AMS 3P's seven slots, one per hotend of the P3C's rack. */
export const AMS3P_SLOT_COUNT = 7;
export const RACK_EXTERNAL_MIN = 247;

interface AmsUnitLike {
  id: number;
  ams_type?: number | null;
  module_type?: string;
  tray?: unknown[];
}

/** Whether an AMS unit is the H3C's AMS 3H. */
export function isAms3hUnit(unit: AmsUnitLike | null | undefined): boolean {
  if (!unit) return false;
  if (unit.ams_type === AMS3H_TYPE || unit.module_type === 'n10a') return true;
  return unit.id === AMS3H_UNIT_ID && (unit.tray?.length ?? 0) > 4;
}

/** Whether an AMS unit is the P3C's AMS 3P (type 7, module n11a, or unit 33). */
export function isAms3pUnit(unit: AmsUnitLike | null | undefined): boolean {
  if (!unit) return false;
  if (unit.ams_type === AMS3P_TYPE || unit.module_type === 'n11a') return true;
  return unit.id === AMS3P_UNIT_ID && (unit.tray?.length ?? 0) > 4;
}

/** Whether an AMS unit is a rack AMS (AMS 3H or AMS 3P): one slot per hotend. */
export function isRackAmsUnit(unit: AmsUnitLike | null | undefined): boolean {
  return isAms3hUnit(unit) || isAms3pUnit(unit);
}

/** How many slots a rack AMS unit has: nine on the AMS 3H, seven on the AMS 3P, else 0. */
export function rackSlotCount(unit: AmsUnitLike | null | undefined): number {
  if (isAms3hUnit(unit)) return RACK_SLOT_COUNT;
  if (isAms3pUnit(unit)) return AMS3P_SLOT_COUNT;
  return 0;
}

function modelKey(model: string | null | undefined): string {
  return (model || '').toUpperCase().replace(/[\s-]/g, '');
}

/** Whether a model is an H3C (display name or model code N10). */
export function isH3cModel(model: string | null | undefined): boolean {
  const key = modelKey(model);
  return key === 'H3C' || key === 'N10';
}

/** Whether a model is a P3C (display name or model code N11). */
export function isP3cModel(model: string | null | undefined): boolean {
  const key = modelKey(model);
  return key === 'P3C' || key === 'N11';
}

/** Whether a model is a rack printer with one hotend per rack AMS slot (H3C, P3C). */
export function isRackPrinterModel(model: string | null | undefined): boolean {
  return isH3cModel(model) || isP3cModel(model);
}

/** Global tray id of AMS 3H slot `slot` (0-8): 28 + slot. */
export function ams3hGlobalTrayId(slot: number): number {
  return AMS3H_TRAY_BASE + slot;
}

/** Global tray id of AMS 3P slot `slot` (0-6): 37 + slot. */
export function ams3pGlobalTrayId(slot: number): number {
  return AMS3P_TRAY_BASE + slot;
}

/** The AMS 3H slot (0-8) of global tray `trayId`, else null. */
export function ams3hSlotOf(trayId: number | null | undefined): number | null {
  if (typeof trayId !== 'number') return null;
  const slot = trayId - AMS3H_TRAY_BASE;
  return slot >= 0 && slot < RACK_SLOT_COUNT ? slot : null;
}

/** The AMS 3P slot (0-6) of global tray `trayId`, else null. */
export function ams3pSlotOf(trayId: number | null | undefined): number | null {
  if (typeof trayId !== 'number') return null;
  const slot = trayId - AMS3P_TRAY_BASE;
  return slot >= 0 && slot < AMS3P_SLOT_COUNT ? slot : null;
}

/** The tray_id an external input is stored under: 254 -> 0, 255 -> 1, 247-253 -> 2-8. */
export function externalSlotIndex(trayId: number): number {
  if (trayId === 254 || trayId === 255) return trayId - 254;
  return trayId - RACK_EXTERNAL_MIN + 2;
}

/** The global tray id of the external input stored as (255, slotIndex). */
export function externalTrayId(slotIndex: number): number {
  if (slotIndex === 0 || slotIndex === 1) return 254 + slotIndex;
  return RACK_EXTERNAL_MIN + slotIndex - 2;
}

/** "Ext-n" of an H3C's external input `trayId` (247-255): it feeds hotend 255 - trayId. */
export function rackExternalLabel(trayId: number): string {
  return `Ext-${255 - trayId + 1}`;
}
