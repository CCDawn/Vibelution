import { RouterProvider } from "react-router-dom";

import { Providers } from "./providers";
import { router } from "./router";
import { OperationFeedbackToasts } from "./OperationFeedbackToasts";

export function App() {
  return (
    <Providers>
      <RouterProvider router={router} />
      <OperationFeedbackToasts />
    </Providers>
  );
}
