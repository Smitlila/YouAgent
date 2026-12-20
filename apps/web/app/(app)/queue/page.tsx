import type { Metadata } from "next";

import { QueueView } from "./queue-view";

export const metadata: Metadata = { title: "Production queue" };

export default function QueuePage() {
  return <QueueView />;
}
