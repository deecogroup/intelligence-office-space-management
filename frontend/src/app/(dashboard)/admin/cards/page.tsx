import { Suspense } from "react";
import { ParkingCardsPage } from "@/features/parking/parking-cards-page";

// The page reads `?card=` from the URL, which a static export only knows in the browser.
export default function Page() {
  return (
    <Suspense>
      <ParkingCardsPage />
    </Suspense>
  );
}
