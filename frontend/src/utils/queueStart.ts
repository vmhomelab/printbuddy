import type { Printer, PrintQueueItem } from '../api/client';
import { isPlaceholderDate } from './amsHelpers';
import { parseUTCDate } from './date';
import { compareQueueOrder } from './queueOrder';

/** The scheduler only looks every so often: do not call it late before that. */
const LATE_AFTER_MS = 60_000;

export interface QueueStart {
  /**
   * now: the next one a printer takes, or already on its way there.
   * queued: others go first. scheduled: not before `at`.
   * late: `at` has passed and it still waits.
   * manual: never by itself, somebody has to press start.
   * unassigned: never at all, it has neither a printer nor a model.
   */
  kind: 'now' | 'queued' | 'scheduled' | 'late' | 'manual' | 'unassigned';
  /** Place in line, from 1. Missing for what does not stand in line. */
  place?: number;
  at?: Date;
}

type LinePrinter = Pick<Printer, 'id' | 'model' | 'location' | 'is_active'>;

/** The models an item was queued for; empty for one that has its printer, or nothing. */
function targetModels(item: PrintQueueItem): string[] {
  if (item.printer_id != null) return [];
  const models = item.variants?.length ? item.variants.map((v) => v.target_model) : [item.target_model];
  return models.filter((m): m is string => !!m).map((m) => m.toLowerCase());
}

/**
 * The lines an item stands in: one per printer that could take it, as the
 * scheduler picks them (`_printers_for_model`). A model nobody has yet gets a
 * line of its own.
 */
function linesFor(item: PrintQueueItem, printers: LinePrinter[]): string[] {
  if (item.printer_id != null) return [`printer:${item.printer_id}`];
  const models = targetModels(item);
  const able = printers.filter((p) =>
    p.is_active
    && models.includes(p.model?.toLowerCase() ?? '')
    && (!item.target_location || p.location === item.target_location));
  return able.length > 0 ? able.map((p) => `printer:${p.id}`) : models.map((m) => `model:${m}`);
}

/**
 * When each pending item starts, by item id.
 *
 * Whether "ASAP" or "Queue" was picked is not stored: the choice only decides
 * the place in line, and the place can change afterwards. So this reads the
 * line itself, which is also what decides what really happens (#2557, #3018).
 *
 * It follows `print_scheduler.check_queue`: one order over the whole queue
 * (#3200), where a job for one printer and a job for its model both want that
 * printer and the higher one gets it. A job for a model counts as ahead on
 * every printer that could take it, so nothing is called next while something
 * else may still go first.
 */
export function queueStarts(
  queue: PrintQueueItem[],
  { shortestFirst = false, now, printers = [] }: { shortestFirst?: boolean; now: number; printers?: LinePrinter[] },
): Map<number, QueueStart> {
  const starts = new Map<number, QueueStart>();
  const taken = new Map<string, number>();
  const standInLine = (item: PrintQueueItem): number => {
    const lines = linesFor(item, printers);
    const place = Math.min(...lines.map((line) => taken.get(line) ?? 0)) + 1;
    for (const line of lines) taken.set(line, (taken.get(line) ?? 0) + 1);
    return place;
  };

  const pending = queue
    .filter((i) => i.status === 'pending')
    .sort((a, b) => compareQueueOrder(a, b, shortestFirst));

  // The scheduler has already picked these and is sending them to the printer.
  for (const item of pending.filter((i) => i.dispatching)) {
    standInLine(item);
    starts.set(item.id, { kind: 'now', place: 1 });
  }

  for (const item of pending.filter((i) => !i.dispatching)) {
    const at = item.scheduled_time && !isPlaceholderDate(item.scheduled_time)
      ? parseUTCDate(item.scheduled_time) ?? undefined
      : undefined;
    if (item.printer_id == null && targetModels(item).length === 0) {
      starts.set(item.id, { kind: 'unassigned', at });
    } else if (item.manual_start) {
      starts.set(item.id, { kind: 'manual', at });
    } else if (at && at.getTime() > now) {
      starts.set(item.id, { kind: 'scheduled', at });
    } else {
      // Stands in line; one whose time has come does too.
      const place = standInLine(item);
      const kind = at
        ? now - at.getTime() > LATE_AFTER_MS ? 'late' : 'scheduled'
        : place === 1 ? 'now' : 'queued';
      starts.set(item.id, { kind, place, at });
    }
  }
  return starts;
}

const WAITING_ORDER: QueueStart['kind'][] = ['scheduled', 'manual', 'unassigned'];

/** What a collapsed group shows: the start of the copy that goes first. */
export function firstQueueStart(starts: (QueueStart | undefined)[]): QueueStart | undefined {
  // In line before not in line yet; then by place, or by kind and time.
  return starts
    .filter((s): s is QueueStart => !!s)
    .sort((a, b) =>
      (a.place ?? Infinity) === (b.place ?? Infinity)
        ? WAITING_ORDER.indexOf(a.kind) - WAITING_ORDER.indexOf(b.kind) || (a.at?.getTime() ?? 0) - (b.at?.getTime() ?? 0)
        : (a.place ?? Infinity) - (b.place ?? Infinity))[0];
}
