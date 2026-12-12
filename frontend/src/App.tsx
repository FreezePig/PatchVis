import { CoordinateWorkbench } from './components/CoordinateWorkbench';
import { ServiceShell } from './components/ServiceShell';

export default function App() {
  return <ServiceShell>{(server, chooseService) => <CoordinateWorkbench server={server} chooseService={chooseService} />}</ServiceShell>;
}
