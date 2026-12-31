import { describe, it, expect } from 'vitest';
import type { PrintQueueItem } from '../../api/client';
import { firstQueueStart, queueStarts } from '../../utils/queueStart';

const now = Date.UTC(2026, 11, 30, 12, 0, 0);
const at = (minutes: number) => new Date(now + minutes * 60_000).toISOString();
let position = 0;
const item = (id: number, over: Partial<PrintQueueItem> = {}) =>
  ({ id, status: 'pending', printer_id: 4, position: ++position, manual_start: false, scheduled_time: null, ...over }) as PrintQueueItem;
const printer = (id: number, model: string, over: object = {}) => ({ id, model, location: null, is_active: true, ...over });
const forModel = (model: string, over: Partial<PrintQueueItem> = {}): Partial<PrintQueueItem> =>
  ({ printer_id: null, target_model: model, ...over });
const kinds = (items: PrintQueueItem[], options: { shortestFirst?: boolean; printers?: ReturnType<typeof printer>[] } = {}) =>
  Object.fromEntries([...queueStarts(items, { now, ...options })].map(([id, s]) => [id, s.place ? `${s.kind} ${s.place}` : s.kind]));

describe('queueStarts', () => {
  it('calls the first in line now, and numbers the ones behind it', () => {
    expect(kinds([item(1), item(2), item(3)])).toEqual({ 1: 'now 1', 2: 'queued 2', 3: 'queued 3' });
  });

  it('goes by position and then by id, not by the order of the list', () => {
    expect(kinds([item(1, { position: 9 }), item(3, { position: 1 }), item(2, { position: 1 })]))
      .toEqual({ 2: 'now 1', 3: 'queued 2', 1: 'queued 3' });
  });

  it('gives every printer its own line', () => {
    expect(kinds([item(1), item(2, { printer_id: 1 }), item(3)])).toEqual({ 1: 'now 1', 2: 'now 1', 3: 'queued 2' });
  });

  describe('scheduled', () => {
    it('stays out of the line until its time comes', () => {
      expect(kinds([item(1, { scheduled_time: at(60) }), item(2)])).toEqual({ 1: 'scheduled', 2: 'now 1' });
      expect(kinds([item(1, { scheduled_time: at(-30) }), item(2)])).toEqual({ 1: 'late 1', 2: 'queued 2' });
    });

    it('gets a minute before it is called late', () => {
      expect(kinds([item(1, { scheduled_time: at(-0.5) })])).toEqual({ 1: 'scheduled 1' });
    });
  });

  it('gives a manual print no place in line, whatever its position or time says', () => {
    const manual = { manual_start: true };
    expect(kinds([item(1, manual), item(2, { ...manual, scheduled_time: at(-60) }), item(3), item(4, manual), item(5)]))
      .toEqual({ 1: 'manual', 2: 'manual', 3: 'now 1', 4: 'manual', 5: 'queued 2' });
  });

  describe('shortest job first', () => {
    const minutes = (print_time: number | null, over: Partial<PrintQueueItem> = {}) => ({ print_time_seconds: print_time && print_time * 60, ...over });

    it('goes by print time instead of position, and puts an unknown time last', () => {
      const queue = [item(1, minutes(null)), item(2, minutes(90)), item(3, minutes(10))];
      expect(kinds(queue, { shortestFirst: true })).toEqual({ 3: 'now 1', 2: 'queued 2', 1: 'queued 3' });
      expect(kinds(queue)).toEqual({ 1: 'now 1', 2: 'queued 2', 3: 'queued 3' });
    });

    it('lets a print that was already jumped go first', () => {
      expect(kinds([item(1, minutes(10)), item(2, minutes(90, { been_jumped: true }))], { shortestFirst: true }))
        .toEqual({ 2: 'now 1', 1: 'queued 2' });
    });

    it('breaks a tie by position', () => {
      expect(kinds([item(1, minutes(10, { position: 1002 })), item(2, minutes(10, { position: 1001 }))], { shortestFirst: true }))
        .toEqual({ 2: 'now 1', 1: 'queued 2' });
    });
  });

  describe('a job for a model', () => {
    const [x1, x2, mini] = [printer(1, 'X1C'), printer(2, 'X1C'), printer(3, 'A1 Mini')];

    it('is in one line with the jobs for a printer of that model', () => {
      expect(kinds([item(1, forModel('X1C')), item(2, { printer_id: 1 }), item(3, { printer_id: 3 })], { printers: [x1, mini] }))
        .toEqual({ 1: 'now 1', 2: 'queued 2', 3: 'now 1' });
      expect(kinds([item(1, { printer_id: 1 }), item(2, forModel('X1C'))], { printers: [x1, mini] }))
        .toEqual({ 1: 'now 1', 2: 'queued 2' });
    });

    it('is next when one of the printers has nobody before it', () => {
      expect(kinds([item(1, { printer_id: 1 }), item(2, forModel('X1C')), item(3, { printer_id: 2 })], { printers: [x1, x2] }))
        .toEqual({ 1: 'now 1', 2: 'now 1', 3: 'queued 2' });
    });

    it('only counts active printers in the place it asks for', () => {
      const printers = [printer(1, 'X1C', { location: 'Attic' }), printer(2, 'X1C', { location: 'Cellar' }), printer(5, 'X1C', { is_active: false })];
      expect(kinds([item(1, { printer_id: 1 }), item(2, { printer_id: 5 }), item(3, forModel('x1c', { target_location: 'Attic' })), item(4, { printer_id: 2 })], { printers }))
        .toEqual({ 1: 'now 1', 2: 'now 1', 3: 'queued 2', 4: 'now 1' });
    });

    it('waits on every model it was sliced for', () => {
      const variants = ['X1C', 'A1 Mini'].map((target_model, i) => ({ library_file_id: i, filename: '', target_model, position: i }));
      const both = forModel('X1C', { variants });
      expect(kinds([item(1, { printer_id: 1 }), item(2, both), item(3, { printer_id: 3 })], { printers: [x1, mini] }))
        .toEqual({ 1: 'now 1', 2: 'now 1', 3: 'queued 2' });
    });

    it('still has a line while no printer of that model is known', () => {
      expect(kinds([item(1, forModel('X1C')), item(2, forModel('X1C')), item(3, forModel('P1S'))]))
        .toEqual({ 1: 'now 1', 2: 'queued 2', 3: 'now 1' });
    });
  });

  it('says that a print without a printer or a model never starts, and gives it no place', () => {
    const nobody = { printer_id: null, target_model: null };
    expect(kinds([item(1, nobody), item(2, { ...nobody, manual_start: true }), item(3)])).toEqual({ 1: 'unassigned', 2: 'unassigned', 3: 'now 1' });
  });

  it('puts the print that is being sent first, wherever it stood', () => {
    expect(kinds([item(1), item(2, { dispatching: true }), item(3)])).toEqual({ 2: 'now 1', 1: 'queued 2', 3: 'queued 3' });
  });

  it('leaves out a running print: the first one waiting is next', () => {
    expect(kinds([item(1, { status: 'printing' }), item(2), item(3)])).toEqual({ 2: 'now 1', 3: 'queued 2' });
  });
});

describe('firstQueueStart', () => {
  const [soon, later] = [new Date(now), new Date(now + 1)];

  it('shows the copy that goes first', () => {
    expect(firstQueueStart([{ kind: 'manual' }, { kind: 'queued', place: 3 }, { kind: 'queued', place: 2 }])).toEqual({ kind: 'queued', place: 2 });
    expect(firstQueueStart([{ kind: 'late', place: 2, at: soon }, { kind: 'now', place: 1 }])?.kind).toBe('now');
    expect(firstQueueStart([{ kind: 'queued', place: 3 }, { kind: 'late', place: 2, at: soon }])?.kind).toBe('late');
  });

  it('prefers what stands in line, then the clock, then what needs a person', () => {
    expect(firstQueueStart([{ kind: 'scheduled', at: soon }, { kind: 'queued', place: 4 }])?.kind).toBe('queued');
    expect(firstQueueStart([{ kind: 'unassigned' }, { kind: 'manual' }, { kind: 'scheduled', at: later }, { kind: 'scheduled', at: soon }])?.at).toBe(soon);
    expect(firstQueueStart([undefined, { kind: 'unassigned' }, { kind: 'manual' }])?.kind).toBe('manual');
  });

  it('has nothing to show for a group that is not waiting', () => {
    expect(firstQueueStart([undefined])).toBeUndefined();
  });
});
