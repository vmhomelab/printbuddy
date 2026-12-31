import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const deniedPermissions = new Set<string>();
const mockUseAuth = {
  user: { id: 1, username: 'operator', permissions: [] as string[] },
  authEnabled: true,
  loading: false,
  isAdmin: false,
  login: vi.fn(),
  loginWithToken: vi.fn(),
  logout: vi.fn(),
  refreshAuth: vi.fn(),
  hasPermission: vi.fn((permission: string) => !deniedPermissions.has(permission)),
  hasAnyPermission: vi.fn((...perms: string[]) => perms.some((p) => !deniedPermissions.has(p))),
  canModify: vi.fn(() => true),
};

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => mockUseAuth };
});

vi.mock('../../api/client', async () => {
  const actual = await vi.importActual<typeof import('../../api/client')>('../../api/client');
  return {
    ...actual,
    api: {
      ...actual.api,
      getSettings: vi.fn(),
      getBindableHASelectEntities: vi.fn(),
      createHASelect: vi.fn(),
      updateHASelect: vi.fn(),
      deleteHASelect: vi.fn(),
    },
  };
});

import { HASelectModal } from '../../components/HASelectModal';
import { api } from '../../api/client';
import type { PrinterHASelect } from '../../api/client';
import { render } from '../utils';

const getSettings = vi.mocked(api.getSettings);
const getEntities = vi.mocked(api.getBindableHASelectEntities);
const createHASelect = vi.mocked(api.createHASelect);
const updateHASelect = vi.mocked(api.updateHASelect);
const deleteHASelect = vi.mocked(api.deleteHASelect);

const PRINTERS = [{ id: 2, name: 'H3C' }] as never;

function settings(overrides = {}) {
  return {
    ha_enabled: true,
    ha_url: 'http://homeassistant.local:8123',
    ha_token: 'token',
    ...overrides,
  } as never;
}

describe('HASelectModal', () => {
  beforeEach(() => {
    deniedPermissions.clear();
    mockUseAuth.hasPermission.mockClear();
    getSettings.mockReset();
    getEntities.mockReset();
    createHASelect.mockReset();
    updateHASelect.mockReset();
    deleteHASelect.mockReset();
    getEntities.mockResolvedValue([]);
  });

  it('warns and disables Save on create when Home Assistant is not configured', async () => {
    getSettings.mockResolvedValue(settings({ ha_enabled: false }));
    render(<HASelectModal printers={PRINTERS} onClose={vi.fn()} />);

    expect(await screen.findByText(/Home Assistant is not configured/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Save/i })).toBeDisabled();
    expect(getEntities).not.toHaveBeenCalled();
  });

  it('filters entities, auto-fills display name, and creates with visibility flags', async () => {
    getSettings.mockResolvedValue(settings());
    getEntities.mockResolvedValue([
      {
        entity_id: 'select.office_h3c_live_view_camera',
        friendly_name: 'H3C Live View',
        state: 'main',
        domain: 'select',
        options: ['main', 'birdseye'],
      },
      {
        entity_id: 'input_select.exhaust_mode',
        friendly_name: 'Exhaust Mode',
        state: 'Auto',
        domain: 'input_select',
        options: ['Off', 'Auto'],
      },
    ]);
    createHASelect.mockResolvedValue({ id: 10 } as PrinterHASelect);
    const onClose = vi.fn();

    render(<HASelectModal printers={PRINTERS} onClose={onClose} />);
    expect(await screen.findByText('H3C Live View')).toBeInTheDocument();
    expect(screen.getByText('main, birdseye')).toBeInTheDocument();

    const user = userEvent.setup();
    await user.type(screen.getByPlaceholderText('Search select entities...'), 'birdseye');
    expect(screen.queryByText('Exhaust Mode')).not.toBeInTheDocument();

    await user.click(screen.getByText('H3C Live View'));
    await user.click(screen.getByLabelText(/Show in camera view/i));
    await user.click(screen.getByRole('button', { name: /Save/i }));

    await waitFor(() =>
      expect(createHASelect).toHaveBeenCalledWith({
        printer_id: 2,
        name: 'H3C Live View',
        entity_id: 'select.office_h3c_live_view_camera',
        show_on_printer_card: true,
        show_in_camera_view: true,
      })
    );
    expect(onClose).toHaveBeenCalled();
  });

  it('supports editing and deleting an existing binding even when HA is unconfigured', async () => {
    getSettings.mockResolvedValue(settings({ ha_enabled: false }));
    const existing: PrinterHASelect = {
      id: 5,
      printer_id: 2,
      name: 'Camera Lens',
      entity_id: 'select.office_h3c_live_view_camera',
      show_on_printer_card: true,
      show_in_camera_view: false,
      sort_order: 0,
      last_state: 'main',
      last_options: ['main', 'birdseye'],
      last_changed: null,
      last_checked: null,
      created_at: '2026-12-16T00:00:00',
      updated_at: '2026-12-16T00:00:00',
    };
    updateHASelect.mockResolvedValue({ ...existing, show_in_camera_view: true });
    deleteHASelect.mockResolvedValue({ message: 'Removed' });
    const onClose = vi.fn();

    render(<HASelectModal select={existing} printers={PRINTERS} onClose={onClose} />);
    expect(await screen.findByText('select.office_h3c_live_view_camera')).toBeInTheDocument();
    const saveBtn = screen.getByRole('button', { name: /Save/i });
    expect(saveBtn).not.toBeDisabled();

    const user = userEvent.setup();
    await user.click(screen.getByLabelText(/Show in camera view/i));
    await user.click(saveBtn);
    await waitFor(() =>
      expect(updateHASelect).toHaveBeenCalledWith(5, {
        name: 'Camera Lens',
        entity_id: 'select.office_h3c_live_view_camera',
        show_on_printer_card: true,
        show_in_camera_view: true,
      })
    );

    await user.click(screen.getByRole('button', { name: /Delete/i }));
    await waitFor(() => expect(deleteHASelect).toHaveBeenCalledWith(5));
  });

  it('exposes dialog semantics, accessible labels, selection state, and focus management', async () => {
    getSettings.mockResolvedValue(settings());
    getEntities.mockResolvedValue([
      {
        entity_id: 'select.a',
        friendly_name: 'Lens A',
        state: 'main',
        domain: 'select',
        options: ['main'],
      },
      {
        entity_id: 'select.b',
        friendly_name: 'Lens B',
        state: 'wide',
        domain: 'select',
        options: ['wide'],
      },
    ]);
    const opener = document.createElement('button');
    opener.textContent = 'Open';
    document.body.appendChild(opener);
    opener.focus();

    const { unmount } = render(<HASelectModal printers={PRINTERS} onClose={vi.fn()} />);

    const dialog = screen.getByRole('dialog', { name: /Add Home Assistant Select/i });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(document.activeElement).toBe(dialog);

    const printerSelect = await screen.findByLabelText(/^Printer$/i);
    const entitySearch = screen.getByLabelText(/^Entity$/i);
    const nameInput = screen.getByLabelText(/^Display name$/i);
    expect(printerSelect.tagName).toBe('SELECT');
    expect(entitySearch.tagName).toBe('INPUT');
    expect(nameInput.tagName).toBe('INPUT');

    const lensABtn = (await screen.findByText('Lens A')).closest('button')!;
    const lensBBtn = screen.getByText('Lens B').closest('button')!;
    expect(lensABtn).toHaveAttribute('aria-pressed', 'false');
    expect(lensBBtn).toHaveAttribute('aria-pressed', 'false');

    const user = userEvent.setup();
    await user.click(lensABtn);
    expect(lensABtn).toHaveAttribute('aria-pressed', 'true');
    expect(lensBBtn).toHaveAttribute('aria-pressed', 'false');

    // Shift+Tab from the dialog wraps to its last enabled control (Save).
    dialog.focus();
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /Save/i }));
    // Tab from the last enabled control wraps back to the first (Close).
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /Close/i }));

    unmount();
    expect(document.activeElement).toBe(opener);
    opener.remove();
  });

  it('separates Save and Delete button permissions when editing', async () => {
    getSettings.mockResolvedValue(settings());
    const existing: PrinterHASelect = {
      id: 5,
      printer_id: 2,
      name: 'Camera Lens',
      entity_id: 'select.office_h3c_live_view_camera',
      show_on_printer_card: true,
      show_in_camera_view: false,
      sort_order: 0,
      last_state: 'main',
      last_options: ['main', 'birdseye'],
      last_changed: null,
      last_checked: null,
      created_at: '2026-12-16T00:00:00',
      updated_at: '2026-12-16T00:00:00',
    };

    deniedPermissions.add('smart_plugs:delete');
    const { unmount } = render(<HASelectModal select={existing} printers={PRINTERS} onClose={vi.fn()} />);
    expect(await screen.findByRole('button', { name: /Save/i })).not.toBeDisabled();
    expect(screen.getByRole('button', { name: /Delete/i })).toBeDisabled();
    unmount();

    deniedPermissions.clear();
    deniedPermissions.add('smart_plugs:update');
    render(<HASelectModal select={existing} printers={PRINTERS} onClose={vi.fn()} />);
    expect(await screen.findByRole('button', { name: /Save/i })).toBeDisabled();
    expect(screen.getByLabelText(/^Display name$/i)).toBeDisabled();
    expect(screen.getByRole('button', { name: /Delete/i })).not.toBeDisabled();
  });

  it('blocks dismiss while pending and does not call onClose after unmount', async () => {
    getSettings.mockResolvedValue(settings({ ha_enabled: false }));
    const existing: PrinterHASelect = {
      id: 5,
      printer_id: 2,
      name: 'Camera Lens',
      entity_id: 'select.office_h3c_live_view_camera',
      show_on_printer_card: true,
      show_in_camera_view: false,
      sort_order: 0,
      last_state: 'main',
      last_options: ['main', 'birdseye'],
      last_changed: null,
      last_checked: null,
      created_at: '2026-12-16T00:00:00',
      updated_at: '2026-12-16T00:00:00',
    };
    let resolveUpdate: ((val: PrinterHASelect) => void) | null = null;
    updateHASelect.mockImplementation(
      () => new Promise<PrinterHASelect>((resolve) => {
        resolveUpdate = resolve;
      })
    );
    const onClose = vi.fn();

    const { unmount } = render(<HASelectModal select={existing} printers={PRINTERS} onClose={onClose} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: /Save/i }));
    await waitFor(() => expect(resolveUpdate).not.toBeNull());

    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: /Close/i })).toBeDisabled();
    expect(onClose).not.toHaveBeenCalled();

    unmount();
    resolveUpdate!(existing);
    await new Promise((r) => setTimeout(r, 0));
    expect(onClose).not.toHaveBeenCalled();
  });
});
