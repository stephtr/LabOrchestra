import { lazy, Suspense, useState } from 'react';
import logoDark from '../../docs/assets/laborchestra-logo-dark.svg';
import logoLight from '../../docs/assets/laborchestra-logo-light.svg';
import { Dashboard } from './Dashboard';
import { DevicesPage } from './DevicesPage';
import { ProceduresPage } from './ProceduresPage';
import { ReportPopups } from './ReportPopups';
import { SettingsPage } from './SettingsPage';
import { usePath } from './router';
import { isDemo, login, useStoreFields } from './store';
import { Button, ErrorText, FormRow, Input } from './ui';

/** The walkthrough of the demo: its own chunk, which only the demo loads. */
const DemoTour = lazy(() => import('./demo/Tour'));

function Login({ error }: { error: string | null }) {
	const [token, setToken] = useState('');
	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<form
				className="flex w-full max-w-sm flex-col gap-4 rounded-xl border border-line bg-panel p-6 shadow-lg"
				onSubmit={(e) => {
					e.preventDefault();
					void login(token);
				}}
			>
				<img src={logoLight} alt="LabOrchestra" className="h-9 self-start dark:hidden" />
				<img src={logoDark} alt="LabOrchestra" className="hidden h-9 self-start dark:block" />
				<FormRow label="Access token" htmlFor="token" hint="The server prints a login link that contains it when it starts.">
					<Input id="token" type="password" autoFocus value={token} onChange={(e) => setToken(e.target.value)} />
				</FormRow>
				{error && <ErrorText>{error}</ErrorText>}
				<Button variant="primary" disabled={!token.trim()}>Sign in</Button>
			</form>
		</div>
	);
}

export default function App() {
	const { connection, loginError } = useStoreFields('connection', 'loginError');
	const path = usePath();
	if (connection === 'login') return <Login error={loginError} />;
	return (
		<div className="flex h-screen flex-col">
			{path.startsWith('/devices') ? <DevicesPage /> : path.startsWith('/settings') ? <SettingsPage /> : path.startsWith('/procedures') ? <ProceduresPage /> : <Dashboard />}
			<ReportPopups />
			{isDemo() && <Suspense fallback={null}><DemoTour /></Suspense>}
		</div>
	);
}
