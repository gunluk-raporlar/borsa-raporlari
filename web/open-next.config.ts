import { defineCloudflareConfig } from "@opennextjs/cloudflare";

// Ek önbellek bağlayıcısı yok: ISR sayfaları (page.js, durum, rapor/[tarih])
// isolate içi varsayılan önbellekle çalışır. R2 kovası eklenirse
// r2IncrementalCache buraya bağlanır.
export default defineCloudflareConfig({});
