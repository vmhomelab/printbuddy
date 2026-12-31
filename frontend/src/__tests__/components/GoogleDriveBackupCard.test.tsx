import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { GoogleDriveBackupCard } from '../../components/GoogleDriveBackupCard';
import { api } from '../../api/client';

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({
      user: { id: 1, username: 'admin', permissions: [] as string[] },
      authEnabled: true,
      loading: false,
      isAdmin: true,
      login: vi.fn(),
      loginWithToken: vi.fn(),
      logout: vi.fn(),
      refreshAuth: vi.fn(),
      hasPermission: vi.fn(() => true),
      hasAnyPermission: vi.fn(() => true),
      canModify: vi.fn(() => true),
    }) };
});

const stored = {
  gdrive_backup_enabled: false,
  gdrive_client_id: 'cid',
  gdrive_client_secret: '********',
  gdrive_refresh_token: '********',
};

describe('GoogleDriveBackupCard', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api, 'getSettings').mockResolvedValue(stored as never);
  });

  it('never sends a stored secret back: blank secret fields are omitted from the save', async () => {
    const update = vi.spyOn(api, 'updateSettings').mockResolvedValue(stored as never);
    render(<GoogleDriveBackupCard />);
    const user = userEvent.setup();
    await waitFor(() => expect(screen.getByLabelText('Client ID')).toHaveValue('cid'));
    await user.type(screen.getByLabelText('Refresh token'), ' newtoken ');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(update).toHaveBeenCalledWith({ gdrive_client_id: 'cid', gdrive_refresh_token: 'newtoken' });
  });

  it('shows the test result from the server', async () => {
    vi.spyOn(api, 'testGoogleDriveBackup').mockResolvedValue({ success: false, message: 'invalid_grant' });
    render(<GoogleDriveBackupCard />);
    const user = userEvent.setup();
    const button = await screen.findByRole('button', { name: 'Test connection' });
    await waitFor(() => expect(button).toBeEnabled());
    await user.click(button);
    expect(await screen.findByRole('status')).toHaveTextContent('invalid_grant');
  });
});
