import { describe, it, expect } from 'vitest';
import { printerPanelState } from '../../utils/printerStatus';

const online = (state: string) => ({ connected: true, state });
const off = { connected: false, state: null };
const panel = (over: Partial<Parameters<typeof printerPanelState>[0]>) =>
  printerPanelState({
    status: online('IDLE'),
    hasSevereError: false,
    requirePlateClear: true,
    awaitingPlateClear: false,
    ...over,
  });

describe('printerPanelState', () => {
  it('says nothing before the status has loaded', () => {
    expect(panel({ status: undefined, plugState: 'ON' })).toEqual({ power: null, plate: null, print: null });
  });

  it('is all clear on a printer that is on and ready', () => {
    expect(panel({})).toEqual({ power: 'on', plate: 'free', print: 'ready' });
  });

  describe('power', () => {
    it('follows the connection without a plug', () => {
      expect(panel({}).power).toBe('on');
      expect(panel({ status: off }).power).toBe('off');
    });

    it('believes the plug before a connection that has not noticed yet', () => {
      expect(panel({ status: online('RUNNING'), plugState: 'OFF' })).toEqual({ power: 'off', plate: 'free', print: null });
    });

    it('tells a powered printer that does not answer from one that is off', () => {
      expect(panel({ status: off, plugState: 'ON' }).power).toBe('unseen');
      expect(panel({ status: off, plugState: 'OFF' }).power).toBe('off');
    });

    it('falls back to the connection when the plug cannot be read', () => {
      expect(panel({ plugState: null }).power).toBe('on');
      expect(panel({ status: off, plugState: undefined }).power).toBe('off');
    });
  });

  describe('plate', () => {
    it('is in use from heating to the end of a pause', () => {
      for (const state of ['PREPARE', 'SLICING', 'RUNNING', 'PAUSE']) {
        expect(panel({ status: online(state) }).plate).toBe('inUse');
      }
    });

    it('waits after a print, also with the printer switched off', () => {
      expect(panel({ status: online('FINISH'), awaitingPlateClear: true }).plate).toBe('waiting');
      expect(panel({ status: off, awaitingPlateClear: true }).plate).toBe('waiting');
    });

    it('is never called free while the queue would still wait', () => {
      // _is_printer_idle: connected, plate confirmed, and one of these three states.
      for (const state of ['IDLE', 'FINISH', 'FAILED']) {
        expect(panel({ status: online(state) }).plate).toBe('free');
        expect(panel({ status: online(state), awaitingPlateClear: true }).plate).toBe('waiting');
      }
      for (const state of ['PREPARE', 'SLICING', 'RUNNING', 'PAUSE', 'OFFLINE', 'SOMETHING_NEW']) {
        for (const awaitingPlateClear of [true, false]) {
          expect(panel({ status: online(state), awaitingPlateClear }).plate).not.toBe('free');
        }
      }
      expect(panel({ status: { connected: true, state: null } }).plate).not.toBe('free');
    });

    it('is left out when the plate check is off', () => {
      expect(panel({ status: online('FINISH'), requirePlateClear: false, awaitingPlateClear: true }).plate).toBeNull();
    });
  });

  describe('print', () => {
    it('tells printing from paused', () => {
      expect(panel({ status: online('RUNNING') }).print).toBe('printing');
      expect(panel({ status: online('PAUSE') }).print).toBe('paused');
    });

    it('tells an error that can go on from one that ended the print', () => {
      expect(panel({ status: online('PAUSE'), hasSevereError: true }).print).toBe('fault');
      expect(panel({ status: online('IDLE'), hasSevereError: true }).print).toBe('failed');
    });

    it('shows how the last print ended until the plate is confirmed', () => {
      const waits = { status: online('FINISH'), awaitingPlateClear: true };
      expect(panel({ ...waits, lastPrintStatus: 'completed' }).print).toBe('finished');
      expect(panel({ ...waits, lastPrintStatus: 'failed' }).print).toBe('failed');
      expect(panel({ ...waits, lastPrintStatus: 'cancelled' }).print).toBe('cancelled');
      expect(panel({ status: online('FAILED'), lastPrintStatus: 'failed' }).print).toBe('ready');
    });

    it('keeps that result for a printer that was switched off', () => {
      expect(panel({ status: off, awaitingPlateClear: true, lastPrintStatus: 'failed' }).print).toBe('failed');
      expect(panel({ status: off, lastPrintStatus: 'failed' }).print).toBeNull();
    });

    it('goes by the printer when there is no plate check', () => {
      const ended = { requirePlateClear: false, lastPrintStatus: 'failed' };
      expect(panel({ ...ended, status: online('FAILED') }).print).toBe('failed');
      expect(panel({ ...ended, status: online('IDLE') }).print).toBe('ready');
    });
  });
});
