import { lazy, Suspense, type ComponentType } from 'react';

export function lazyPanel<Props extends object>(load: () => Promise<{default: ComponentType<Props>}>) {
  const Panel = lazy(load);
  return (props: Props) => <Suspense fallback={<p role="status">正在打开工作区…</p>}><Panel {...props}/></Suspense>;
}
