import { useEffect, useState } from "react";

export type RightIndexPanel = "conversations" | "members";

export function useChatConversationIndexChrome({ standardGroupRoomActive }: { standardGroupRoomActive: boolean }) {
  const [rightIndexPanel, setRightIndexPanel] = useState<RightIndexPanel>("conversations");

  useEffect(() => {
    if (!standardGroupRoomActive) setRightIndexPanel("conversations");
  }, [standardGroupRoomActive]);

  return { rightIndexPanel, setRightIndexPanel };
}
