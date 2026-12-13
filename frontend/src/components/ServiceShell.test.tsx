// @vitest-environment-options {"url":"https://patchvis.example.org/"}
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import App from '../App';

it('labels a directly hosted service by hostname and never offers a desktop picker over HTTPS', async () => {
  const fetch = vi.fn(async (path: string) => {
    if (path.endsWith('/servers')) return Response.json({ items: [{ server_id: 'local', kind: 'local', name: '本地' }] });
    if (path.endsWith('/service')) return Response.json({ service_id: 'owner', capabilities: {
      coordinate_collections: true, direct_open: true, native_picker: true,
    } });
    if (path.endsWith('/workspaces')) return Response.json({ items: [] });
    return Response.json({ path: null, parent: null, roots: [], directories: [], files: [] });
  });
  vi.stubGlobal('fetch', fetch);
  render(<QueryClientProvider client={new QueryClient()}><App /></QueryClientProvider>);
  await waitFor(() => expect(screen.getByRole('button', { name: '打开文件' })).toBeEnabled());
  expect(screen.getByTestId('service-button')).toHaveTextContent('当前服务器 · patchvis.example.org');
  expect(screen.getByRole('main')).toHaveTextContent('当前服务器 · patchvis.example.org');
  for (const name of ['打开文件', '打开工作区']) {
    fireEvent.click(screen.getByRole('button', { name }));
    const dialog = within(screen.getByRole('dialog', { name }));
    expect(dialog.getByText('当前服务器 · patchvis.example.org')).toBeVisible();
    await dialog.findByText(/联系服务管理员/);
    expect(dialog.queryByText(/本机|当前电脑/)).toBeNull();
    fireEvent.click(dialog.getByRole('button', { name: '取消' }));
  }
  fireEvent.click(screen.getByTestId('service-button'));
  const chooser = screen.getByRole('dialog');
  expect(chooser).toHaveTextContent('当前服务器 · patchvis.example.org');
  expect(chooser).not.toHaveTextContent(/本机|当前电脑|本地服务/);
  fireEvent.click(within(chooser).getByText('当前服务器认证'));
  expect(within(chooser).getByLabelText('当前服务器令牌')).toBeVisible();
  expect(within(chooser).getByRole('button', { name: '验证并使用当前服务器' })).toBeDisabled();
  expect(fetch.mock.calls.every(([path]) => !path.includes('/filesystem/pick') && !path.includes('/proxy/'))).toBe(true);
});
