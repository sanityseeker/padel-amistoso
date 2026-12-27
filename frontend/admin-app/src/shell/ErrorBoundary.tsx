import { Component, useState, type ErrorInfo, type ReactNode } from 'react';
import { Button, Text } from '@mantine/core';
import { IconAlertTriangle } from '@tabler/icons-react';
import { t as tx } from '../i18n';
import { NetworkError, serverReachable } from '../network';
import { ErrorScreen, errorScreenClasses } from './ErrorScreen';

function Fallback({ message }: { message: string }) {
  const [checking, setChecking] = useState(false);
  const [offline, setOffline] = useState(false);
  // A reload without the server would leave the browser's offline page.
  const reload = async () => {
    setChecking(true);
    setOffline(false);
    if (await serverReachable()) return window.location.reload();
    setChecking(false);
    setOffline(true);
  };
  return (
    <ErrorScreen
      icon={<IconAlertTriangle size={34} stroke={1.6} />}
      title={tx('Something went wrong')}
      actions={
        <Button loading={checking} onClick={() => void reload()}>
          {tx('Reload')}
        </Button>
      }
    >
      <Text c="dimmed">{tx('The page could not be loaded. Reloading usually fixes it.')}</Text>
      {offline && (
        <Text c="red" role="alert">
          {tx(new NetworkError().message)}
        </Text>
      )}
      {message && (
        <Text size="xs" c="dimmed" ff="monospace" className={errorScreenClasses.detail}>
          {message}
        </Text>
      )}
    </ErrorScreen>
  );
}

type Props = {
  children: ReactNode;
  // A new value clears a caught error (the shell passes the pathname), so leaving a broken page
  // recovers without remounting the subtree on every navigation.
  resetKey?: unknown;
};

export class ErrorBoundary extends Component<Props, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(error, info.componentStack);
  }
  componentDidUpdate(prev: Props) {
    if (this.state.error && !Object.is(prev.resetKey, this.props.resetKey)) {
      this.setState({ error: null });
    }
  }
  render() {
    return this.state.error ? <Fallback message={this.state.error.message} /> : this.props.children;
  }
}
