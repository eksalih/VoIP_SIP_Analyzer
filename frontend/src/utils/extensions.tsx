import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api } from "./api";

interface Ctx { names: Record<string, string>; reload: () => void; }
const ExtensionNamesContext = createContext<Ctx>({ names: {}, reload: () => {} });

/** Loads the admin's extension names once per sign-in; a failure just means numbers show alone. */
export function ExtensionNamesProvider({ children }: { children: ReactNode }) {
  const [names, setNames] = useState<Record<string, string>>({});
  const reload = useCallback(() => {
    api.getExtensions()
      .then((r) => setNames(Object.fromEntries(r.extensions.map((e) => [e.extension, e.name]))))
      .catch(() => {});
  }, []);
  useEffect(reload, [reload]);
  const value = useMemo(() => ({ names, reload }), [names, reload]);
  return <ExtensionNamesContext.Provider value={value}>{children}</ExtensionNamesContext.Provider>;
}

export function useExtensionNames() { return useContext(ExtensionNamesContext); }

/** Plain text for places that cannot hold markup: "Reception (1001)" or just "1001". */
export function useExtLabel() {
  const { names } = useExtensionNames();
  return (ext: string | null | undefined) => {
    if (!ext) return "—";
    return names[ext] ? `${names[ext]} (${ext})` : ext;
  };
}

/** An extension as the name with the number beside it, or the number alone. */
export function Ext({ value }: { value: string | null | undefined }) {
  const { names } = useExtensionNames();
  if (!value) return <>—</>;
  const name = names[value];
  return name ? <><span className="ext-name">{name}</span> <span className="ext-num">{value}</span></> : <>{value}</>;
}
