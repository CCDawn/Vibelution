import { createContext, useContext } from "react";
import * as workbenchConfigApi from "../../api/config";

export const ConfigTransport = createContext<typeof workbenchConfigApi>(workbenchConfigApi);

export function useConfigApi() {
  return useContext(ConfigTransport);
}
