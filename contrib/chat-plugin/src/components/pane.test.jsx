// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

import { render, screen } from "@testing-library/react";
import { Pane } from "./pane";

test("Pane renders its children and lets callers override the default padding", () => {
  render(<Pane className="p-0">Conversation</Pane>);

  const pane = screen.getByText("Conversation");
  expect(pane).toHaveClass("p-0", "overflow-y-auto");
  expect(pane).not.toHaveClass("p-4");
});
