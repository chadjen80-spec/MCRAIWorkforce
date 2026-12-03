import { Suspense } from "react";
import { MeetingRoomFromRoute } from "@/components/meetings/MeetingRoom";

export default function MeetingPage() {
  return (
    <Suspense fallback={null}>
      <MeetingRoomFromRoute />
    </Suspense>
  );
}
