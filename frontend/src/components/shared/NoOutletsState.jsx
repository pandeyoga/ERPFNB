/** NoOutletsState — empty state untuk halaman yang barisnya = toko, saat belum ada toko (instalasi baru) atau
 *  konteks Brand/Toko kosong. Admin mendapat tombol "Tambah toko"; pengguna lain diberi tahu untuk menghubungi admin.
 *  Dipakai agar halaman tidak menampilkan kerangka loading tanpa akhir (audit 30 Nov, UI-4). */
import { useNavigate } from "react-router-dom";
import { Store } from "lucide-react";
import EmptyState from "@/components/shared/EmptyState";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";

export const ADD_OUTLET_PATH = "/admin/master/outlets";

export default function NoOutletsState({ title = "Belum ada toko", description, testId = "no-outlets" }) {
  const { user } = useAuth();
  const navigate = useNavigate();
  const canAdd = canOpenPath(user, ADD_OUTLET_PATH);
  return (
    <EmptyState
      icon={Store}
      title={title}
      description={description || (canAdd
        ? "Tambahkan brand & toko dulu — halaman ini menampilkan satu baris per toko."
        : "Anda belum diberi akses ke toko mana pun. Hubungi admin untuk menambahkan akses toko.")}
      action={canAdd ? (
        <Button onClick={() => navigate(ADD_OUTLET_PATH)} data-testid={`${testId}-add`}>Tambah toko</Button>
      ) : null}
      testId={testId}
    />
  );
}
