import ast
import shutil
from pathlib import Path

BOT_PATH = Path("bot.py")
BACKUP_PATH = Path("bot.py.bak")

REPLACEMENTS: list[tuple[str, str]] = [
    # --- Constants & Comments ---
    (
        "# Max 25% max_hp per serangan (min 4 serangan)",
        "# Max 25% max_hp per attack (min 4 attacks)",
    ),
    (
        "# Max 18% max_hp per serangan (min 6 serangan)",
        "# Max 18% max_hp per attack (min 6 attacks)",
    ),
    (
        "# Max 12% max_hp per serangan (min 9 serangan)",
        "# Max 12% max_hp per attack (min 9 attacks)",
    ),
    (
        "# Max 8% max_hp per serangan (min 13 serangan)",
        "# Max 8% max_hp per attack (min 13 attacks)",
    ),
    (
        "# 30 menit untuk mulai setelah spawn",
        "# 30 minutes to start after spawn",
    ),
    (
        "# 45 menit untuk mulai setelah spawn",
        "# 45 minutes to start after spawn",
    ),
    (
        "# 60 menit untuk mulai setelah spawn",
        "# 60 minutes to start after spawn",
    ),
    (
        "# 90 menit untuk mulai setelah spawn",
        "# 90 minutes to start after spawn",
    ),
    (
        "# Ubah ke True jika hanya Admin/Owner yang boleh !raid spawn",
        "# Set to True if only Admin/Owner can run !raid spawn",
    ),
    (
        "# Cooldown spawn per user (Admin/Owner bypass); 0 untuk matikan",
        "# Spawn cooldown per user (Admin/Owner bypass); 0 to disable",
    ),
    (
        "# ascension_saat_ini: (biaya_shard, biaya_jades) untuk naik ke tahap berikutnya",
        "# current_ascension: (shard_cost, jade_cost) to advance to the next stage",
    ),
    (
        '# ---------- Icons (ganti ke "<:nama:id>" untuk custom emoji server) ----------',
        '# ---------- Icons (replace with "<:name:id>" for custom server emojis) ----------',
    ),
    # --- MAPS & Map Helpers ---
    (
        '"Stasiun penelitian luar angkasa milik Herta."',
        '"A space research station belonging to Herta."',
    ),
    (
        '"Planet es beku yang menyimpan kota Belobog."',
        '"A frozen ice planet housing the city of Belobog."',
    ),
    (
        '"Kapal raksasa Silkpunk dari aliansi Xianzhou."',
        '"A massive Silkpunk flagship of the Xianzhou Alliance."',
    ),
    (
        '"Planet perayaan di balik hamparan dunia mimpi."',
        '"The Planet of Festivities hidden within a vast dreamscape."',
    ),
    (
        '"Negeri abadi para Chrysos Heir dan Titan."',
        '"The eternal land of the Chrysos Heirs and Titans."',
    ),
    (
        '"Dunia fantasi penuh teka-teki dan misteri."',
        '"A fantasy world filled with riddles and mysteries."',
    ),
    (
        '"Metropolis bintang di garis batas penjelajahan."',
        '"A star metropolis at the frontier of exploration."',
    ),
    ('"Map tidak ditemukan."', '"Map not found."'),
    (
        '''f"Terkunci — floor di **{prev_map['name']}** belum tersedia."''',
        '''f"Locked — floors in **{prev_map['name']}** are not available yet."''',
    ),
    (
        '''f"Selesaikan semua floor di **{prev_map['name']}** terlebih dahulu."''',
        '''f"Clear all floors in **{prev_map['name']}** first."''',
    ),
    # --- Map Embeds, MapView, FloorEndView, start_floor_battle ---
    ("Coming Soon — belum ada floor", "Coming Soon — no floors yet"),
    ("Pilih map di dropdown bawah", "Select a map from the dropdown below"),
    ("Belum ada floor di map ini.", "No floors in this map yet."),
    (
        "Pilih floor di dropdown bawah atau ketik {PREFIX}floor <num>",
        "Select a floor from the dropdown below or type {PREFIX}floor <num>",
    ),
    ("Terkunci — selesaikan map sebelumnya", "Locked — clear the previous map"),
    ("Coming Soon (belum ada floor)", "Coming Soon (no floors yet)"),
    ("} clear • Floor ", "} cleared • Floor "),
    (
        "Pilih map untuk melihat daftar Floor...",
        "Select a map to view its floors...",
    ),
    (
        "Pilih floor untuk langsung bertarung...",
        "Select a floor to battle right away...",
    ),
    ('label="Kembali ke Map"', 'label="Back to Maps"'),
    ('"Game tidak ditemukan."', '"Game not found."'),
    (
        "Buka `{PREFIX}map` untuk melihat progres.",
        "Open `{PREFIX}map` to check your progress.",
    ),
    # --- VS Image Renderer (logs & comments) ---
    (
        "[VS] Gambar tidak ditemukan di JSON untuk:",
        "[VS] Image not found in JSON for:",
    ),
    ("[VS] Gagal baca file lokal ", "[VS] Failed to read local file "),
    ("[VS] File lokal tidak ditemukan:", "[VS] Local file not found:"),
    (
        "# Pakai cache lokal di disk kalau sebelumnya sudah pernah ter-download",
        "# Use local disk cache if previously downloaded",
    ),
    ("[VS] Gagal download ", "[VS] Failed to download "),
    ("[percobaan {attempt + 1}/2]:", "[attempt {attempt + 1}/2]:"),
    (
        "# naikkan ke 1.15 - 1.3 kalau mau lebih zoom ke wajah",
        "# increase to 1.15 - 1.3 to zoom closer to the face",
    ),
    ("[VS] Gagal decode gambar ", "[VS] Failed to decode image "),
    (
        "# Mode multi-unit (2 - 4 karakter): grid rapi tanpa tumpuk",
        "# Multi-unit mode (2 - 4 characters): clean non-overlapping grid",
    ),
    (
        "# Gradasi tipis di bawah tiap kotak + garis tepi warna elemen",
        "# Subtle bottom gradient on each tile + element-colored border",
    ),
    (
        "# Sedikit gelapkan gambar dasar agar stamp akhir menonjol",
        "# Slightly darken base image so the final stamp stands out",
    ),
    (
        "# Pill MVP di tengah atas (khusus battle multi-karakter seperti 4v1)",
        "# Top-center MVP pill (for multi-character battles such as 4v1)",
    ),
    # --- on_command_error ---
    (
        '"Kamu tidak punya izin untuk menjalankan command ini."',
        '"You do not have permission to run this command."',
    ),
    (
        '"User tidak ditemukan. Pastikan kamu mention `@user` yang benar."',
        '"User not found. Make sure you mention a valid `@user`."',
    ),
    (
        "Cooldown! Coba lagi dalam `{error.retry_after:.1f}s`.",
        "Cooldown! Try again in `{error.retry_after:.1f}s`.",
    ),
    (
        '"Bot tidak punya izin (permission) untuk menjalankan aksi ini di channel tersebut."',
        '"The bot does not have permission to perform this action in that channel."',
    ),
    (
        '"Terjadi error database sementara. Coba lagi sebentar."',
        '"A temporary database error occurred. Please try again shortly."',
    ),
    (
        '"Terjadi error tak terduga saat menjalankan command."',
        '"An unexpected error occurred while running this command."',
    ),
    # --- Abilities ---
    (
        "Pilih ability di dropdown bawah untuk melihat deskripsi • atau {PREFIX}abilities <nama/id>",
        "Select an ability from the dropdown below to view its description • or {PREFIX}abilities <name/id>",
    ),
    ('"Belum ada deskripsi."', '"No description yet."'),
    ("Digunakan Oleh ({len(users)})", "Used By ({len(users)})"),
    (
        '"Pilih ability lain di dropdown bawah atau klik Kembali ke Daftar."',
        '"Select another ability from the dropdown below or click Back to List."',
    ),
    (
        '"Pilih Skill untuk lihat deskripsi..."',
        '"Select a Skill to view its description..."',
    ),
    (
        '"Pilih Ultimate untuk lihat deskripsi..."',
        '"Select an Ultimate to view its description..."',
    ),
    ('label="Kembali ke Daftar"', 'label="Back to List"'),
    (
        "Ability `{query}` tidak ditemukan. Cek daftar dengan `{PREFIX}abilities`.",
        "Ability `{query}` not found. Check the list with `{PREFIX}abilities`.",
    ),
    # --- Dex ---
    ('"Deskripsi belum tersedia."', '"Description not available yet."'),
    ('"Belum ada karakter."', '"No characters yet."'),
    (
        "Halaman {page + 1}/{total_pages} • Pilih karakter di dropdown untuk lihat Skill & Ultimate",
        "Page {page + 1}/{total_pages} • Select a character from the dropdown to view Skill & Ultimate",
    ),
    (
        '"Pilih karakter lain di dropdown atau tekan Kembali."',
        '"Select another character from the dropdown or click Back."',
    ),
    (
        '"Pilih karakter untuk lihat Skill & Ult..."',
        '"Select a character to view Skill & Ult..."',
    ),
    ('label="Kembali",', 'label="Back",'),
    (
        '"Belum ada karakter di database."',
        '"No characters in the database yet."',
    ),
    (
        "Karakter `{query}` tidak ditemukan. Cek daftar lengkap dengan `{PREFIX}dex`.",
        "Character `{query}` not found. Check the full list with `{PREFIX}dex`.",
    ),
    # --- Banners ---
    ('or "Kosong"', 'or "Empty"'),
    ("✅ **Banner Aktif**", "✅ **Active Banner**"),
    ("Kalah 50/50 (Standard Pool)", "Lost 50/50 (Standard Pool)"),
    ("➖ Tidak ada 50/50", "➖ No 50/50"),
    ("📊 Pity Kamu", "📊 Your Pity"),
    (
        "Pilih banner di dropdown bawah untuk ganti aktif • Cek semua karakter: {PREFIX}dex",
        "Select a banner from the dropdown below to switch • View all characters: {PREFIX}dex",
    ),
    ('desc += " • Aktif"', 'desc += " • Active"'),
    (
        '"Pilih banner aktif untuk !pull..."',
        '"Select active banner for !pull..."',
    ),
    ('"Banner tidak ditemukan."', '"Banner not found."'),
    (
        '''Belum ada konfigurasi `banners` untuk **{game['name']}**.''',
        '''No `banners` configuration found for **{game['name']}**.''',
    ),
    (
        'f"Banner `{q_clean}` tidak ditemukan. Pilihan: "',
        'f"Banner `{q_clean}` not found. Options: "',
    ),
    # --- Level & Ascend ---
    (
        '"Jumlah level minimal `1` (atau ketik `max`)."',
        '"Level amount must be at least `1` (or type `max`)."',
    ),
    (
        '''f"Kamu belum punya **{char['name']}**."''',
        '''f"You don't own **{char['name']}** yet."''',
    ),
    (
        '''f"**{char['name']}** sudah maksimal di **`Lv.{MAX_LEVEL}/{MAX_LEVEL}`** (`A{MAX_ASCENSION}`)."''',
        '''f"**{char['name']}** is already maxed out at **`Lv.{MAX_LEVEL}/{MAX_LEVEL}`** (`A{MAX_ASCENSION}`)."''',
    ),
    (
        '''f"**{char['name']}** mentok di **`Lv.{cur_lv}/{cap}`** (`A{asc}`).\\n"''',
        '''f"**{char['name']}** hit the cap at **`Lv.{cur_lv}/{cap}`** (`A{asc}`).\\n"''',
    ),
    (
        '''f"Ascend dulu pakai `{PREFIX}ascend {char['name']}` → cap **`{next_cap}`** "''',
        '''f"Ascend first with `{PREFIX}ascend {char['name']}` → cap **`{next_cap}`** "''',
    ),
    (
        '''f"(biaya: {ICONS['shard']} **`{s_cost}`** + {ICONS['jade']} **`{j_cost:,}`**)."''',
        '''f"(cost: {ICONS['shard']} **`{s_cost}`** + {ICONS['jade']} **`{j_cost:,}`**)."''',
    ),
    (
        'f"Shard tidak cukup untuk naik ke **`Lv.{cur_lv + 1}`**.\\n"',
        'f"Not enough shards to reach **`Lv.{cur_lv + 1}`**.\\n"',
    ),
    (
        '''f"Butuh {ICONS['shard']} **`{need}`**, punya **`{shard_bal}`**."''',
        '''f"Need {ICONS['shard']} **`{need}`**, you have **`{shard_bal}`**."''',
    ),
    (
        '"Gagal mengurangi shard. Coba lagi."',
        '"Failed to deduct shards. Please try again."',
    ),
    (
        '''f"\\n{ICONS['target']} Mentok cap `A{asc}` — lanjut `{PREFIX}ascend {char['name']}` "''',
        '''f"\\n{ICONS['target']} Hit `A{asc}` cap — run `{PREFIX}ascend {char['name']}` "''',
    ),
    (
        '''f"Biaya: {ICONS['shard']} **`{total_cost:,}`** (sisa: `{rem_shards:,}`)"''',
        '''f"Cost: {ICONS['shard']} **`{total_cost:,}`** (remaining: `{rem_shards:,}`)"''',
    ),
    (
        '''f"**{char['name']}** sudah di Ascension maksimal **`A{MAX_ASCENSION}`** (cap `Lv.{MAX_LEVEL}`)."''',
        '''f"**{char['name']}** is already at max Ascension **`A{MAX_ASCENSION}`** (cap `Lv.{MAX_LEVEL}`)."''',
    ),
    (
        '''f"**{char['name']}** harus mencapai **`Lv.{cap}`** dulu sebelum Ascension "''',
        '''f"**{char['name']}** must reach **`Lv.{cap}`** before ascending "''',
    ),
    (
        '''f"(sekarang `Lv.{cur_lv}/{cap}`). Pakai `{PREFIX}level {char['name']} max`."''',
        '''f"(currently `Lv.{cur_lv}/{cap}`). Use `{PREFIX}level {char['name']} max`."''',
    ),
    (
        '''f"Material tidak cukup untuk Ascend **{char['name']}** (`A{asc} → A{asc + 1}`, cap `{next_cap}`):\\n"''',
        '''f"Not enough materials to ascend **{char['name']}** (`A{asc} → A{asc + 1}`, cap `{next_cap}`):\\n"''',
    ),
    (
        '''f"Biaya: {ICONS['shard']} **`{shard_cost:,}`** (sisa: `{rem_shards:,}`) • "''',
        '''f"Cost: {ICONS['shard']} **`{shard_cost:,}`** (remaining: `{rem_shards:,}`) • "''',
    ),
    (
        '''f"{ICONS['jade']} **`{jade_cost:,}`** (sisa: `{rem_jades:,}`)\\n"''',
        '''f"{ICONS['jade']} **`{jade_cost:,}`** (remaining: `{rem_jades:,}`)\\n"''',
    ),
    (
        '''f"Lanjut naik level: `{PREFIX}level {char['name']} max`"''',
        '''f"Continue leveling: `{PREFIX}level {char['name']} max`"''',
    ),
    # --- Map Command ---
    (
        'f"Map `{q_clean}` tidak ditemukan. Cek daftar di `{PREFIX}map`."',
        'f"Map `{q_clean}` not found. Check the list with `{PREFIX}map`."',
    ),
    (
        '''f"{ICONS['lock']} {reason} Cek `{PREFIX}map`."''',
        '''f"{ICONS['lock']} {reason} Check `{PREFIX}map`."''',
    ),
    # --- Admin Commands ---
    ("— Kasih karakter\\n", "— Grant a character\\n"),
    (
        "— Tambah/kurangi Jade (bisa minus)\\n",
        "— Add/remove Jades (negative allowed)\\n",
    ),
    ("— Tambah/kurangi Shards\\n", "— Add/remove Shards\\n"),
    ("— Set level karakter\\n", "— Set a character's level\\n"),
    ("— Set pity & guaranteed\\n", "— Set pity & guaranteed status\\n"),
    ("— Reset cooldown daily & replay\\n", "— Reset daily & replay cooldowns\\n"),
    ('— Hapus semua data pemain"', '— Delete all player data"'),
    (
        '"Hanya untuk Bot Owner atau Server Administrator"',
        '"Bot Owner or Server Administrator only"',
    ),
    (
        '"Command ini hanya untuk **Bot Owner** atau **Administrator** server."',
        '"This command is only for the **Bot Owner** or server **Administrators**."',
    ),
    (
        'f"Argumen kurang. Cek `{PREFIX}admin` untuk format command."',
        'f"Missing argument. Check `{PREFIX}admin` for command usage."',
    ),
    (
        'f"Argumen tidak valid. Cek `{PREFIX}admin` untuk format command."',
        'f"Invalid argument. Check `{PREFIX}admin` for command usage."',
    ),
    (
        'f"Tidak ada karakter di `games/{DEFAULT_GAME}.json`."',
        'f"No characters found in `games/{DEFAULT_GAME}.json`."',
    ),
    (
        'f"Karakter `{raw}` tidak ditemukan."',
        'f"Character `{raw}` not found."',
    ),
    (
        '''f"{ICONS['cleared']} Memberikan **`{copies}x`** {el_icon(char['element'])} **{char['name']}** "''',
        '''f"{ICONS['cleared']} Granted **`{copies}x`** {el_icon(char['element'])} **{char['name']}** "''',
    ),
    (
        'f"ke {member.mention} *(sekarang `E{eid}`, total `{total_copies}x` copy)*."',
        'f"to {member.mention} *(now `E{eid}`, total `{total_copies}x` copies)*."',
    ),
    (
        '''f"{ICONS['cleared']} {ICONS['jade']} **`{sign}{amount:,}`** Stellar Jades untuk {member.mention} "''',
        '''f"{ICONS['cleared']} {ICONS['jade']} **`{sign}{amount:,}`** Stellar Jades for {member.mention} "''',
    ),
    (
        'f"*(saldo sekarang: **`{new_bal:,}`**)*."',
        'f"*(new balance: **`{new_bal:,}`**)*."',
    ),
    (
        'f"{member.mention} tidak punya cukup shards untuk dikurangi `{abs(amount)}`."',
        'f"{member.mention} does not have enough shards to remove `{abs(amount)}`."',
    ),
    (
        '''f"{ICONS['cleared']} {ICONS['shard']} **`{sign}{amount:,}`** {SHARD_ITEM} untuk {member.mention} "''',
        '''f"{ICONS['cleared']} {ICONS['shard']} **`{sign}{amount:,}`** {SHARD_ITEM} for {member.mention} "''',
    ),
    (
        'f"*(total shards sekarang: **`{total:,}`**)*."',
        'f"*(total shards now: **`{total:,}`**)*."',
    ),
    (
        'f"Karakter `{parts[0]}` tidak ditemukan."',
        'f"Character `{parts[0]}` not found."',
    ),
    (
        '''f"{member.mention} belum punya **{char['name']}**. Pakai `givechar` dulu."''',
        '''f"{member.mention} does not own **{char['name']}** yet. Use `givechar` first."''',
    ),
    (
        '''f"{ICONS['cleared']} Level **{char['name']}** milik {member.mention} diubah ke **`Lv.{target_lv}`**."''',
        '''f"{ICONS['cleared']} Set {member.mention}'s **{char['name']}** level to **`Lv.{target_lv}`**."''',
    ),
    (
        '''f"{ICONS['cleared']} Pity {member.mention} diubah: **5★ Pity `{pity_5}`**, "''',
        '''f"{ICONS['cleared']} Updated {member.mention}'s pity: **5★ Pity `{pity_5}`**, "''',
    ),
    (
        '''f"{ICONS['cleared']} Cooldown `!daily` dan limit replay harian {member.mention} di-reset."''',
        '''f"{ICONS['cleared']} Reset `!daily` cooldown and daily replay limits for {member.mention}."''',
    ),
    (
        '''f"{ICONS['cleared']} Semua data **{game['name']}** milik {member.mention} telah dihapus."''',
        '''f"{ICONS['cleared']} Wiped all **{game['name']}** data for {member.mention}."''',
    ),
    # --- Raid Boss System ---
    (
        '''"""Set status menjadi 'expired' jika timer lobby/active sudah lewat."""''',
        '''"""Set status to 'expired' if the lobby/active timer has passed."""''',
    ),
    ("Batas Start: <t:{int(expires_at)}:R>", "Start Deadline: <t:{int(expires_at)}:R>"),
    ("Raid Hangus: <t:{int(expires_at)}:R>", "Raid Expires: <t:{int(expires_at)}:R>"),
    ("**Waktu habis — Raid hangus.**", "**Time's up — Raid expired.**"),
    ('f"Elemen: {el_icon(element)}', 'f"Element: {el_icon(element)}'),
    ('value="Belum ada serangan."', 'value="No attacks yet."'),
    ("Spawn ulang: {PREFIX}raid spawn <tier>", "Respawn: {PREFIX}raid spawn <tier>"),
    (
        '"Batas start 30 menit habis — Raid hangus."',
        '"30-minute start deadline passed — Raid expired."',
    ),
    (
        '"Waktu bertarung habis — Raid hangus."',
        '"Battle time ran out — Raid expired."',
    ),
    (
        'f"Tidak ada Raid Boss aktif. Spawn dengan `{PREFIX}raid spawn <tier>`."',
        'f"No active Raid Boss. Spawn one with `{PREFIX}raid spawn <tier>`."',
    ),
    (
        'f"Raid belum dimulai! Host harus klik **Start Raid** atau `{PREFIX}raid start` dulu."',
        '''f"The raid hasn't started yet! The host must click **Start Raid** or run `{PREFIX}raid start` first."''',
    ),
    (
        'f"Waktu habis — Raid sudah hangus. Spawn ulang dengan `{PREFIX}raid spawn <tier>`."',
        '''f"Time's up — Raid has expired. Respawn with `{PREFIX}raid spawn <tier>`."''',
    ),
    (
        'f"Raid Boss sudah tumbang. Spawn ulang dengan `{PREFIX}raid spawn <tier>`."',
        'f"The Raid Boss has already been defeated. Respawn with `{PREFIX}raid spawn <tier>`."',
    ),
    ('"Belum ada di raid."', '''"You're not in this raid yet."'''),
    (
        'f"Cooldown serangan: tunggu **`{rem}s`** lagi (<t:{ready_at}:R>)."',
        'f"Attack cooldown: wait **`{rem}s`** more (<t:{ready_at}:R>)."',
    ),
    (
        'f"Game `{game_id}` tidak ditemukan."',
        'f"Game `{game_id}` not found."',
    ),
    (
        '"Data karakter bos tidak ditemukan."',
        '"Boss character data not found."',
    ),
    (
        'f"Tim kamu kosong! Set dulu dengan `{PREFIX}team set <1-4> <nama>`."',
        'f"Your team is empty! Set it first with `{PREFIX}team set <1-4> <name>`."',
    ),
    ('"Raid Boss telah dibatalkan."', '"The Raid Boss has been canceled."'),
    ('"Waktu habis — Raid sudah hangus."', '''"Time's up — Raid has expired."'''),
    (
        '"Raid Boss baru saja tumbang oleh pemain lain."',
        '"The Raid Boss was just defeated by another player."',
    ),
    (
        '"Raid Boss baru saja tumbang atau sudah hangus."',
        '"The Raid Boss was just defeated or has expired."',
    ),
    (" (capped dari ", " (capped from "),
    (
        "tidak memberi DMG (HP bos tidak turun)",
        "dealt no DMG (Boss HP unchanged)",
    ),
    ("⏳ Cooldown selesai <t:{ready_at}:R>", "⏳ Cooldown ready <t:{ready_at}:R>"),
    (
        'note="Raid Boss tumbang! Spawn lagi dengan !raid spawn <tier>"',
        'note="Raid Boss defeated! Spawn another with !raid spawn <tier>"',
    ),
    (
        'note=f"Sisa HP: {new_hp:,}/{max_hp:,}"',
        'note=f"HP Remaining: {new_hp:,}/{max_hp:,}"',
    ),
    (
        'note="Waktu habis — Raid hangus!"',
        '''note="Time's up — Raid expired!"''',
    ),
    ('"Undangan ini bukan untuk kamu."', '"This invitation is not for you."'),
    ('"Raid telah dibatalkan."', '"The raid has been canceled."'),
    ('"Raid sudah hangus."', '"The raid has expired."'),
    ('"Raid sudah berakhir."', '"The raid has already ended."'),
    ('"Party Raid sudah penuh."', '"The raid party is full."'),
    ("bergabung ke party Raid!", "joined the raid party!"),
    ("menolak undangan Raid.", "declined the raid invitation."),
    ('"Tidak ada raid."', '"No raid found."'),
    (
        '"Raid hangus karena melewati 30 menit."',
        '"Raid expired after passing 30 minutes."',
    ),
    (
        '"Raid sudah dimulai atau sudah berakhir."',
        '"The raid has already started or ended."',
    ),
    (
        '"Hanya **Host Raid** atau Admin yang bisa memulai."',
        '"Only the **Raid Host** or an Admin can start the raid."',
    ),
    (
        'note=f"Raid dimulai oleh {interaction.user.display_name}!"',
        'note=f"Raid started by {interaction.user.display_name}!"',
    ),
    (
        '"Serangan sedang diproses, tunggu sebentar."',
        '"An attack is already being processed, please wait a moment."',
    ),
    ("Serangan tim dimulai!", "Team attack started!"),
    ('"Tidak ada raid aktif."', '"No active raid."'),
    (
        'f"Tidak ada Raid Boss aktif di channel ini. Spawn dengan `{PREFIX}raid spawn <easy|medium|hard|impossible> [nama]`."',
        'f"No active Raid Boss in this channel. Spawn one with `{PREFIX}raid spawn <easy|medium|hard|impossible> [name]`."',
    ),
    (
        '"Hanya **Bot Owner** atau **Administrator** yang bisa spawn Raid Boss."',
        '"Only the **Bot Owner** or an **Administrator** can spawn a Raid Boss."',
    ),
    (
        """f"Tier harus salah satu dari: `{'`, `'.join(RAID_TIERS.keys())}`." """,
        """f"Tier must be one of: `{'`, `'.join(RAID_TIERS.keys())}`." """,
    ),
    ('"Roster karakter kosong."', '"Character roster is empty."'),
    (
        'f"Masih ada Raid Boss di channel ini (status: **`{active[0].upper()}`**)! "',
        'f"There is already a Raid Boss in this channel (status: **`{active[0].upper()}`**)! "',
    ),
    (
        'f"Pakai `{PREFIX}raid` untuk melihat atau `{PREFIX}raid cancel` untuk membatalkan."',
        'f"Use `{PREFIX}raid` to view it or `{PREFIX}raid cancel` to cancel it."',
    ),
    (
        "Cooldown spawn raid! Bisa spawn lagi <t:{ready_at}:R>.",
        "Raid spawn on cooldown! You can spawn again <t:{ready_at}:R>.",
    ),
    (
        'f"Karakter `{char_query}` tidak ditemukan."',
        'f"Character `{char_query}` not found."',
    ),
    (
        'note=f"Spawned oleh {ctx.author.display_name} — invite teman lalu Start Raid!"',
        'note=f"Spawned by {ctx.author.display_name} — invite friends then click Start Raid!"',
    ),
    (
        '"Tidak ada Raid Boss di channel ini."',
        '"No Raid Boss in this channel."',
    ),
    (
        '"Raid sudah hangus karena melewati batas waktu."',
        '"The raid has expired after passing the time limit."',
    ),
    (
        '"Hanya **Host Raid** atau Admin yang bisa memulai Raid."',
        '"Only the **Raid Host** or an Admin can start the raid."',
    ),
    (
        'note=f"Raid dimulai oleh {ctx.author.display_name}!"',
        'note=f"Raid started by {ctx.author.display_name}!"',
    ),
    (
        '"Hanya **Host Raid** atau Admin yang bisa membatalkan Raid."',
        '"Only the **Raid Host** or an Admin can cancel the raid."',
    ),
    (
        "Raid Boss di channel ini dibatalkan.",
        "Raid Boss in this channel has been canceled.",
    ),
    ('"Tidak bisa mengundang bot."', '"Cannot invite bots."'),
    ('"Raid sudah selesai."', '"The raid has already ended."'),
    (
        '"Hanya **Host Raid** atau Admin yang bisa mengundang pemain."',
        '"Only the **Raid Host** or an Admin can invite players."',
    ),
    (
        'f"{member.mention} sudah ada di party Raid."',
        'f"{member.mention} is already in the raid party."',
    ),
    (
        'f"Party Raid sudah penuh (`{max_party}/{max_party}`)."',
        'f"The raid party is full (`{max_party}/{max_party}`)."',
    ),
    (
        'f"{member.mention} diundang bergabung ke Party Raid oleh {ctx.author.mention}!"',
        'f"{member.mention} has been invited to join the Raid Party by {ctx.author.mention}!"',
    ),
    (
        '"Hanya **Host Raid** atau Admin yang bisa kick anggota."',
        '"Only the **Raid Host** or an Admin can kick members."',
    ),
    (
        'f"Host tidak bisa di-kick. Pakai `{PREFIX}raid cancel` untuk membatalkan."',
        'f"The host cannot be kicked. Use `{PREFIX}raid cancel` to cancel the raid."',
    ),
    (
        'f"{member.mention} tidak ada di party Raid."',
        'f"{member.mention} is not in the raid party."',
    ),
    (
        "dikeluarkan dari party Raid.",
        "has been removed from the raid party.",
    ),
    (
        'f"Host tidak bisa leave. Pakai `{PREFIX}raid cancel` untuk membatalkan."',
        'f"The host cannot leave. Use `{PREFIX}raid cancel` to cancel the raid."',
    ),
    ('"Kamu keluar dari party Raid."', '"You left the raid party."'),
]

# Trim accidental trailing space on the tier tuple
REPLACEMENTS = [
    (old.rstrip() if old.startswith('f"Tier harus') else old, new.rstrip() if new.startswith('f"Tier must') else new)
    for old, new in REPLACEMENTS
]

text = BOT_PATH.read_text(encoding="utf-8")
missing = []
total_hits = 0

for old, new in REPLACEMENTS:
    count = text.count(old)
    if count == 0:
        missing.append(old)
    else:
        text = text.replace(old, new)
        total_hits += count

ast.parse(text)  # Stop before writing if syntax breaks
shutil.copy2(BOT_PATH, BACKUP_PATH)
BOT_PATH.write_text(text, encoding="utf-8")

print(f"Done! Replaced {total_hits} occurrences. Backup saved to {BACKUP_PATH}")
if missing:
    print(f"Not found ({len(missing)}):")
    for m in missing:
        print("  -", repr(m))
