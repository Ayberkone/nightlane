# LinkedIn draft (English + Turkish)

Draft for the owner, nothing posted. Numbers are from [`blog-nights.md`](blog-nights.md); re-run `night_stats.py` and update them if you have newer data.

**How to post:** attach `docs/assets/demo.gif` (or `docs/assets/dashboard.png`) to the post. Put the repo link in the **first comment**, not in the post body (LinkedIn shows posts with outside links to fewer people). Post on a weekday morning and stay around for an hour to answer comments.

**First comment (both languages):**

> GitHub: https://github.com/Ayberkone/nightlane
> Try it in 30 seconds, no API key needed: `pipx install nightlane && autopilot demo`

---

## English

AI coding agents are great at saying "done." Less great at actually committing.

I've been leaving Claude Code running overnight on real work. The model's coding wasn't the problem. The problems were:
→ a task ticked ✅ with no commit behind it
→ the run dying at 2 am: a usage limit, a stuck terminal tab, the laptop going to sleep, or a loop on the same task

So I built nightlane, an open-source tool that runs coding agents unattended and only counts progress git can prove.

How it works:
• You write a goal file with small, numbered units
• The agent does one unit per cycle, with a fresh context each time
• A unit counts only if its commit really exists in git
• In the morning you get a report: VERIFIED (git proves it) vs CLAIMED (the agent only says so)

In 3 nights it ran 25 lanes, 237 cycles and about 47 hours of unattended work. Most of what broke wasn't the AI: 6 times the resume prompt never reached the terminal, and all 6 recovered on their own.

What I learned: with autonomous agents, the hard part isn't intelligence. It's accountability.

Python 3.9+, no dependencies, MIT licensed. Works with Claude Code, Codex CLI and Gemini CLI. Link in the first comment 👇

#AI #ClaudeCode #DeveloperTools #OpenSource #AIAgents

---

## Türkçe

Yapay zeka kodlama ajanları "bitti" demekte çok başarılı. Gerçekten commit atmakta o kadar değil.

Bir süredir Claude Code'u geceleri gerçek işler üzerinde tek başına çalıştırıyorum. Sorun modelin kod yazması değildi. Sorunlar şunlardı:
→ ✅ işaretlenmiş ama arkasında commit olmayan görevler
→ gece 2'de ölen çalışmalar: kullanım limiti, takılan terminal sekmesi, uykuya geçen laptop ya da aynı görevde dönen bir döngü

Ben de nightlane'i yazdım: kodlama ajanlarını gözetimsiz çalıştıran ve yalnızca git'in kanıtlayabildiği ilerlemeyi sayan açık kaynak bir araç.

Nasıl çalışıyor:
• Küçük, numaralı adımlardan oluşan bir hedef dosyası yazıyorsunuz
• Ajan her döngüde tek bir adım yapıyor, her seferinde temiz bir context ile
• Bir adım ancak commit'i git'te gerçekten varsa sayılıyor
• Sabah bir rapor geliyor: VERIFIED (git kanıtlıyor) ve CLAIMED (sadece ajan öyle diyor)

3 gecede 25 hat, 237 döngü ve yaklaşık 47 saatlik gözetimsiz çalışma oldu. Bozulanların çoğu yapay zeka değildi: 6 kez devam komutu terminale hiç ulaşmadı ve 6'sı da kendi kendine toparlandı.

Öğrendiğim şey: otonom ajanlarda zor olan zeka değil, hesap verebilirlik.

Python 3.9+, bağımlılık yok, MIT lisanslı. Claude Code, Codex CLI ve Gemini CLI ile çalışıyor. Link ilk yorumda 👇

#YapayZeka #ClaudeCode #YazılımGeliştirme #AçıkKaynak #AIAgents
