import { AuthenticatedChatApp } from "@/components/AuthenticatedChatApp";
import { getChatPilotUiConfig } from "@/lib/chatPilotUiConfig";
import { parseEnabledFlag } from "@/lib/envFlags";

// Read at request time so protected-route runtime configuration is never frozen
// into the static build.
export const dynamic = "force-dynamic";

export default function Page() {
  return (
    <AuthenticatedChatApp
      activityEnabled={parseEnabledFlag(process.env.AI4IA_ACTIVITY_ENABLED)}
      chatPilotCompatibilityEnabled={getChatPilotUiConfig().enabled}
    />
  );
}
