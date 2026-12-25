/** Barang Datang (M-160): PO yang barangnya masih ditunggu di lokasi pengguna → pilih PO → formulir penerimaan (GRForm).
 *  Dipakai menu Persediaan (gudang) dan Outlet (manajer toko); `basePath` = alamat halaman ini di portalnya. */
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { History, PackageOpen, Truck } from "lucide-react";
import { Button } from "@/components/ui/button";
import PageHeader from "@/components/shared/PageHeader";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import ListToolbar, { ListSearch } from "@/components/shared/ListToolbar";
import TablePager from "@/components/shared/TablePager";
import { useDebounce } from "@/hooks/useDebounce";
import { usePaginatedList } from "@/hooks/useListQuery";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { fmtDate, fmtQty, todayJakartaISO } from "@/lib/format";

const PER_PAGE = 20;

/** Janji kirim: tanggalnya, dan berapa hari terlambat. */
function Expected({ date }) {
  if (!date) return <span className="text-muted-foreground">Tidak ditentukan</span>;
  const late = Math.round((new Date(todayJakartaISO()) - new Date(date)) / 86400000);
  return (
    <span>
      {fmtDate(date)}
      {late >= 0 && <span className="block text-xs text-amber-800 dark:text-amber-400">{late ? `Terlambat ${late} hari` : "Hari ini"}</span>}
    </span>
  );
}

const itemText = (po) => po.items.map((i) => `${i.name} ${fmtQty(i.qty)} ${i.unit || ""}`.trim()).join(", ")
  + (po.item_count > po.items.length ? `, dan ${po.item_count - po.items.length} barang lain` : "");

export default function ReceivingList({ basePath }) {
  const navigate = useNavigate();
  const { user } = useAuth();
  const [search, setSearch] = useState("");
  const term = useDebounce(search.trim(), 300);
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [term]);
  // selalu dimuat ulang saat dibuka: PO yang baru saja diterima tidak boleh tampil lagi
  const { data, isLoading, error, refetch } = usePaginatedList("/procurement/receivable-pos", term ? { search: term } : {}, page, PER_PAGE,
    { staleTime: 0, refetchOnMount: "always" });
  const open = (po) => navigate(`${basePath}/new?po=${po.id}`);

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="receiving-page">
      <PageHeader
        icon={Truck}
        title="Barang Datang"
        subtitle="Pesanan ke supplier yang barangnya masih ditunggu di lokasi Anda. Pilih PO-nya saat barang tiba."
        className="mb-0 md:mb-0"
        actions={canOpenPath(user, "/procurement/gr") && (
          <Button asChild variant="outline" data-testid="receiving-history"><Link to="/procurement/gr"><History /> Riwayat penerimaan</Link></Button>
        )}
      />
      <div className="glass-card overflow-hidden" data-testid="receiving-table-card">
        <ListToolbar search={<ListSearch value={search} onChange={setSearch} placeholder="Cari supplier, no. PO, atau barang…"
          ariaLabel="Cari barang datang" testId="receiving-search" className="sm:w-80" />} />
        <DataTable
          rows={data?.data || []}
          loading={isLoading}
          rowTestIdPrefix="receiving-row"
          onRowClick={open}
          empty={error ? (
            <EmptyState icon={PackageOpen} title="Daftar gagal dimuat" description="Periksa jaringan, lalu coba lagi."
              actionLabel="Coba lagi" onAction={() => refetch()} />
          ) : (
            <EmptyState icon={PackageOpen} title={term ? "Tidak ditemukan" : "Tidak ada barang yang ditunggu"}
              description={term ? "Coba nama supplier atau nomor PO di surat jalan."
                : "PO muncul di sini setelah disetujui. Barang tiba tanpa PO: hubungi bagian pembelian sebelum diterima."} />
          )}
          columns={[
            { key: "vendor_name", label: "Supplier", primary: true, nowrap: false,
              render: (po) => (
                <span>
                  <span className="font-medium">{po.vendor_name || "Supplier tidak dikenal"}</span>
                  <span className="block text-xs font-normal text-muted-foreground tabular-nums">{po.doc_no}</span>
                </span>
              ) },
            { key: "items", label: "Barang ditunggu", nowrap: false, render: (po) => <span className="text-sm">{itemText(po)}</span> },
            { key: "expected_delivery_date", label: "Dijanjikan", render: (po) => <Expected date={po.expected_delivery_date} /> },
            { key: "outlet_name", label: "Lokasi", render: (po) => po.outlet_name || "—" },
          ]}
          rowAction={(po) => (
            <Button size="sm" onClick={() => open(po)} data-testid={`receiving-open-${po.id}`}><PackageOpen /> Terima</Button>
          )}
        />
        <TablePager page={page} pageSize={PER_PAGE} total={data?.meta?.total || 0} onPage={setPage} testId="receiving-pager" />
      </div>
    </div>
  );
}
