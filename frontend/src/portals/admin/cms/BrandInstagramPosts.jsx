/**
 * BrandInstagramPosts.jsx — Manage Instagram posts per brand
 * Used as a sub-tab inside CMSBrands.jsx
 */
import { useState, useEffect, useCallback } from "react";
import { motion } from "framer-motion";
import {
  Instagram, Plus, Trash2, Pin, PinOff, Eye, EyeOff,
  ExternalLink, Heart, MessageCircle, Loader2, AlertTriangle,
  RefreshCw,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter,
  AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import SimpleSelect from "@/components/shared/SimpleSelect";
import api from "@/lib/api";

const POST_TYPE_OPTIONS = [
  { value: "photo", label: "Photo" },
  { value: "video", label: "Video" },
  { value: "reel", label: "Reel" },
  { value: "carousel", label: "Carousel" },
];

const EMPTY_FORM = {
  post_url: "",
  image_url: "",
  thumbnail_url: "",
  caption: "",
  likes: 0,
  comments: 0,
  post_type: "photo",
  is_pinned: false,
  posted_at: "",
};

export default function BrandInstagramPosts({ brand }) {
  const [posts, setPosts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [deleteId, setDeleteId] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [imgPreview, setImgPreview] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.get(`/admin/cms/brands/${brand.id}/instagram`);
      setPosts(res.data?.data || []);
    } catch (e) {
      toast.error("Gagal memuat IG posts");
    } finally {
      setLoading(false);
    }
  }, [brand.id]);

  useEffect(() => { load(); }, [load]);

  const handleSave = async () => {
    if (!form.image_url) { toast.error("URL gambar wajib diisi"); return; }
    if (!form.caption) { toast.error("Caption wajib diisi"); return; }
    setSaving(true);
    try {
      const payload = {
        ...form,
        likes: Number(form.likes) || 0,
        comments: Number(form.comments) || 0,
        thumbnail_url: form.thumbnail_url || form.image_url,
        posted_at: form.posted_at || new Date().toISOString(),
      };
      await api.post(`/admin/cms/brands/${brand.id}/instagram`, payload);
      toast.success("IG post berhasil ditambahkan!");
      setFormOpen(false);
      setForm(EMPTY_FORM);
      setImgPreview("");
      load();
    } catch (e) {
      toast.error((e.response?.data?.errors?.[0]?.message || e.response?.data?.detail) || "Gagal menyimpan");
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (postId) => {
    setDeleting(true);
    try {
      await api.delete(`/admin/cms/brands/${brand.id}/instagram/${postId}`);
      toast.success("Post dihapus");
      setDeleteId(null);
      load();
    } catch (e) {
      toast.error("Gagal menghapus post");
    } finally {
      setDeleting(false);
    }
  };

  const handlePin = async (postId) => {
    try {
      await api.patch(`/admin/cms/brands/${brand.id}/instagram/${postId}/pin`);
      toast.success("Status pin diupdate");
      load();
    } catch (e) {
      toast.error("Gagal update pin");
    }
  };

  const handleToggleActive = async (post) => {
    try {
      await api.put(`/admin/cms/brands/${brand.id}/instagram/${post.id}`, { active: !post.active });
      toast.success(post.active ? "Post disembunyikan" : "Post ditampilkan");
      load();
    } catch (e) {
      toast.error("Gagal update status");
    }
  };

  const fmtDate = (iso) => {
    try {
      return new Date(iso).toLocaleDateString("id-ID", { day: "numeric", month: "short", year: "numeric" });
    } catch { return "-"; }
  };

  return (
    <div className="space-y-4" data-testid="brand-instagram-mgmt">
      {/* Header */}
      {/* Toolbar (judul panel sudah di header slide-over CMSBrands) */}
      <div className="flex items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">{posts.length} posts terdaftar</p>
        <div className="flex gap-2">
          <Button variant="outline" size="icon" onClick={load} aria-label="Muat ulang" title="Muat ulang" data-testid="ig-posts-refresh">
            <RefreshCw className="w-4 h-4" />
          </Button>
          <Button
            onClick={() => { setForm(EMPTY_FORM); setImgPreview(""); setFormOpen(true); }}
            data-testid="ig-posts-add"
          >
            <Plus className="w-4 h-4" /> Tambah Post
          </Button>
        </div>
      </div>

      {/* Instagram branding hint */}
      <div className="flex items-start gap-3 p-3 bg-gradient-to-r from-purple-50 to-pink-50 dark:from-purple-500/10 dark:to-pink-500/10 border border-pink-100 dark:border-pink-500/20 rounded-xl">
        <Instagram className="w-4 h-4 text-pink-700 dark:text-pink-400 mt-0.5 flex-shrink-0" />
        <p className="text-xs text-muted-foreground">
          Tambahkan post Instagram brand ini secara manual dengan URL gambar dan caption. Posts akan tampil di halaman brand publik sebagai Instagram Feed section.
          {brand.instagram && (
            <a href={`https://instagram.com/${brand.instagram?.replace("@", "")}`} target="_blank" rel="noopener noreferrer"
               className="ml-1 text-pink-700 dark:text-pink-400 hover:underline inline-flex items-center gap-1">
              Lihat profil {brand.instagram} <ExternalLink className="w-3 h-3" />
            </a>
          )}
        </p>
      </div>

      {/* Loading */}
      {loading && (
        <div className="flex items-center justify-center py-12">
          <Loader2 className="w-6 h-6 animate-spin text-muted-foreground" />
        </div>
      )}

      {/* Empty state */}
      {!loading && posts.length === 0 && (
        <div className="flex flex-col items-center justify-center py-12 text-center border-2 border-dashed border-border rounded-xl">
          <Instagram className="w-10 h-10 text-muted-foreground mb-3" />
          <p className="text-sm font-medium text-muted-foreground">Belum ada IG posts untuk {brand.name}</p>
          <p className="text-xs text-muted-foreground mt-1">Klik "Tambah Post" untuk menambahkan</p>
        </div>
      )}

      {/* Posts grid */}
      {!loading && posts.length > 0 && (
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          {posts.map((post) => (
            <motion.div
              key={post.id}
              initial={{ opacity: 0, scale: 0.95 }}
              animate={{ opacity: 1, scale: 1 }}
              className={`relative rounded-xl overflow-hidden border-2 group ${
                post.active !== false ? "border-transparent" : "border-border opacity-50"
              }`}
            >
              {/* Image */}
              <div className="relative aspect-square bg-muted/40">
                <img
                  src={post.thumbnail_url || post.image_url}
                  alt={post.caption?.slice(0, 30)}
                  className="w-full h-full object-cover"
                  loading="lazy"
                  decoding="async"
                  onError={(e) => { e.target.src = ""; }}
                />

                {/* Badges — latar solid di atas foto, teks gelap/putih ≥ 4.5:1 di kedua tema */}
                <div className="absolute top-2 left-2 flex gap-1">
                  {post.is_pinned && (
                    <span className="bg-yellow-400 text-yellow-900 text-xs px-1.5 py-0.5 rounded-full font-bold flex items-center gap-0.5">
                      <Pin className="w-3 h-3" /> PIN
                    </span>
                  )}
                  {post.active === false && (
                    <span className="bg-black/75 text-white text-xs px-1.5 py-0.5 rounded-full">Hidden</span>
                  )}
                </div>

                {/* Overlay actions — juga tampil saat fokus keyboard (focus-within) */}
                <div className="absolute inset-0 bg-black/0 group-hover:bg-black/50 group-focus-within:bg-black/50 transition-all duration-200 flex items-center justify-center gap-2 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100">
                  <Button
                    size="icon-sm"
                    variant={post.is_pinned ? "default" : "secondary"}
                    onClick={() => handlePin(post.id)}
                    title={post.is_pinned ? "Unpin" : "Pin post"}
                    aria-label={post.is_pinned ? "Lepas pin post" : "Pin post"}
                    aria-pressed={!!post.is_pinned}
                    data-testid={`ig-post-pin-${post.id}`}
                  >
                    {post.is_pinned ? <PinOff /> : <Pin />}
                  </Button>
                  <Button
                    size="icon-sm"
                    variant="secondary"
                    onClick={() => handleToggleActive(post)}
                    title={post.active !== false ? "Sembunyikan" : "Tampilkan"}
                    aria-label={post.active !== false ? "Sembunyikan post" : "Tampilkan post"}
                    data-testid={`ig-post-toggle-${post.id}`}
                  >
                    {post.active !== false ? <EyeOff /> : <Eye />}
                  </Button>
                  <Button
                    size="icon-sm"
                    variant="destructive"
                    onClick={() => setDeleteId(post.id)}
                    title="Hapus"
                    aria-label="Hapus post"
                    data-testid={`ig-post-delete-${post.id}`}
                  >
                    <Trash2 />
                  </Button>
                </div>
              </div>

              {/* Caption + stats */}
              <div className="p-2 bg-background">
                <p className="text-xs text-foreground line-clamp-2 leading-relaxed">{post.caption}</p>
                <div className="flex items-center gap-3 mt-1.5">
                  <span className="flex items-center gap-1 text-xs text-muted-foreground">
                    <Heart className="w-3 h-3" /> {post.likes?.toLocaleString("id-ID")}
                  </span>
                  <span className="flex items-center gap-1 text-xs text-muted-foreground">
                    <MessageCircle className="w-3 h-3" /> {post.comments?.toLocaleString("id-ID")}
                  </span>
                  <span className="text-xs text-muted-foreground ml-auto">{fmtDate(post.posted_at)}</span>
                </div>
              </div>
            </motion.div>
          ))}
        </div>
      )}

      {/* Add Post — Dialog design system (fokus terkunci, Esc menutup, aria berlabel) */}
      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent className="max-w-2xl p-0 gap-0 overflow-hidden" data-testid="ig-post-form-dialog">
          <DialogHeader className="p-4 pr-12 border-b bg-gradient-to-r from-purple-50 to-pink-50 dark:from-purple-500/10 dark:to-pink-500/10">
            <DialogTitle className="flex items-center gap-2 text-base">
              <Instagram className="w-5 h-5 text-pink-700 dark:text-pink-400" aria-hidden="true" />
              Tambah Instagram Post — {brand.name}
            </DialogTitle>
            <DialogDescription className="sr-only">
              Isi URL gambar dan caption post Instagram untuk ditampilkan di halaman brand publik.
            </DialogDescription>
          </DialogHeader>

          <div className="p-4 grid sm:grid-cols-2 gap-3 max-h-[70vh] overflow-y-auto">
            {/* Image preview */}
            <div className="sm:col-span-2 space-y-1.5">
              <Label htmlFor="ig-post-url-gambar-utama">URL Gambar Utama *</Label>
              <Input id="ig-post-url-gambar-utama"
                type="url"
                value={form.image_url}
                onChange={(e) => setForm(f => ({ ...f, image_url: e.target.value }))}
                onBlur={(e) => setImgPreview(e.target.value)}
                placeholder="https://images.unsplash.com/..."
                data-testid="ig-post-image-url"
              />
              {imgPreview && (
                <div className="mt-2 relative w-32 h-32 rounded-lg overflow-hidden border">
                  <img src={imgPreview} alt="preview" className="w-full h-full object-cover"
                    loading="lazy" decoding="async" onError={(e) => { e.target.src = ""; setImgPreview(""); }} />
                </div>
              )}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="ig-post-url-thumbnail">URL Thumbnail (opsional)</Label>
              <Input id="ig-post-url-thumbnail"
                type="url"
                value={form.thumbnail_url}
                onChange={(e) => setForm(f => ({ ...f, thumbnail_url: e.target.value }))}
                placeholder="Kosongkan = sama dengan gambar utama"
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="ig-post-url-post-instagram">URL Post Instagram (opsional)</Label>
              <Input id="ig-post-url-post-instagram"
                type="url"
                value={form.post_url}
                onChange={(e) => setForm(f => ({ ...f, post_url: e.target.value }))}
                placeholder="https://www.instagram.com/p/..."
              />
            </div>

            <div className="sm:col-span-2 space-y-1.5">
              <Label htmlFor="ig-post-caption">Caption *</Label>
              <Textarea id="ig-post-caption"
                value={form.caption}
                onChange={(e) => setForm(f => ({ ...f, caption: e.target.value }))}
                rows={4}
                placeholder="Tulis caption Instagram di sini, lengkap dengan hashtag..."
                className="resize-none"
                data-testid="ig-post-caption"
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="ig-post-jumlah-likes">Jumlah Likes</Label>
              <Input id="ig-post-jumlah-likes"
                type="number"
                value={form.likes}
                onChange={(e) => setForm(f => ({ ...f, likes: e.target.value }))}
                min={0}
                className="tabular-nums"
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="ig-post-jumlah-komentar">Jumlah Komentar</Label>
              <Input id="ig-post-jumlah-komentar"
                type="number"
                value={form.comments}
                onChange={(e) => setForm(f => ({ ...f, comments: e.target.value }))}
                min={0}
                className="tabular-nums"
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="ig-post-type">Tipe Post</Label>
              <SimpleSelect
                id="ig-post-type"
                value={form.post_type}
                onValueChange={(v) => setForm(f => ({ ...f, post_type: v }))}
                options={POST_TYPE_OPTIONS}
                testId="bip-post-type"
              />
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="ig-post-tanggal-post">Tanggal Post</Label>
              <Input id="ig-post-tanggal-post"
                type="date"
                value={form.posted_at ? form.posted_at.slice(0, 10) : ""}
                onChange={(e) => setForm(f => ({ ...f, posted_at: e.target.value ? new Date(e.target.value).toISOString() : "" }))}
              />
            </div>

            <div className="sm:col-span-2">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={form.is_pinned}
                  onChange={(e) => setForm(f => ({ ...f, is_pinned: e.target.checked }))}
                  className="rounded"
                  data-testid="ig-post-pinned"
                />
                <span className="text-sm text-foreground">Pin post ini (tampil di urutan teratas)</span>
              </label>
            </div>
          </div>

          <DialogFooter className="gap-2 sm:gap-2 p-4 border-t">
            <Button variant="outline" onClick={() => setFormOpen(false)} data-testid="ig-post-cancel">
              Batal
            </Button>
            <Button onClick={handleSave} disabled={saving} data-testid="ig-post-save">
              {saving ? <><Loader2 className="w-4 h-4 animate-spin" /> Menyimpan...</> : <><Plus className="w-4 h-4" /> Tambah Post</>}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete confirmation — tetap terbuka (spinner) selama penghapusan berjalan, seperti sebelumnya */}
      <AlertDialog open={!!deleteId} onOpenChange={(o) => { if (!o && !deleting) setDeleteId(null); }}>
        <AlertDialogContent className="max-w-sm" data-testid="ig-post-delete-dialog">
          <AlertDialogHeader>
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 shrink-0 bg-red-100 dark:bg-red-500/15 rounded-full flex items-center justify-center">
                <AlertTriangle className="w-5 h-5 text-red-700 dark:text-red-400" aria-hidden="true" />
              </div>
              <div className="space-y-1 text-left">
                <AlertDialogTitle className="text-base">Hapus Post?</AlertDialogTitle>
                <AlertDialogDescription className="text-xs">Post akan disembunyikan dari website</AlertDialogDescription>
              </div>
            </div>
          </AlertDialogHeader>
          <AlertDialogFooter className="gap-2 sm:gap-2">
            <AlertDialogCancel disabled={deleting} className="mt-0">Batal</AlertDialogCancel>
            <Button
              variant="destructive"
              onClick={() => handleDelete(deleteId)}
              disabled={deleting}
              data-testid="ig-post-delete-confirm"
            >
              {deleting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Trash2 className="w-4 h-4" />}
              Hapus
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
