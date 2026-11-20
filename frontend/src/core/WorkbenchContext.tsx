import { Row } from "./presentation";
import { createContext, useContext } from "react";

export type AppState = {
  pid: string;
  project: Row;
  tick: number;
  refresh: () => void;
  act: (fn: () => Promise<any>, success?: string) => Promise<any>;
  notify: (message: string, error?: boolean) => void;
  setPage: (page: string) => void;
  taskOpen: (task: Row) => Promise<void>;
  archiveProject: () => Promise<void>;
};

export const AppContext = createContext<AppState | undefined>(undefined);

export function useApp() {
  const value = useContext(AppContext);
  if (!value) throw new Error("工作台上下文未就绪");
  return value;
}
