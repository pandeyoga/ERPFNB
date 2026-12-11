/** navigationSchema/owner.js — Owner portal navigation. */

import { Crown, Wallet, BellRing } from "lucide-react";

export const ownerNav = {
  id: "owner",
  name: "Eksekutif (Owner)",
  sections: [
    {
      id: "cockpit",
      name: "Owner Cockpit",
      icon: Crown,
      items: [
        { id: "overview", name: "Owner Cockpit", path: "/owner" },
      ],
    },
    {
      id: "financial",
      name: "Cash Position",
      icon: Wallet,
      items: [
        { id: "cash-position", name: "Cash Position", path: "/owner/cash" },
      ],
    },
    {
      id: "digest",
      name: "Alert Settings",
      icon: BellRing,
      items: [
        { id: "digest-settings", name: "Alert Settings", path: "/owner/digest-settings" },
      ],
    },
    // Approval Center dihapus dari sidebar portal: satu inbox global di "Pusat Persetujuan".
  ],
};
