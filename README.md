# Antilalos · Αντίλαλος (RunPod)

Η ίδια εφαρμογή με την έκδοση Windows (repo **Antilalos**), στημένη για RunPod: μετατροπή αρχείων, τραγούδια,
**live από τον browser**, κείμενο σε φωνή, διαχωρισμός, εκπαίδευση. Η μηχανή είναι το
[Applio](https://github.com/IAHispano/Applio) (MIT) στον φάκελο `engine/`.

Το image φτιάχνεται μόνο του σε κάθε αλλαγή στο `main` (GitHub Actions) και είναι το
**`ghcr.io/ndparissos/antilalos-runpod:latest`**.

## Μία φορά: template στο RunPod

Αν έχεις ήδη το **Container Registry Auth `ghcr`** από το MiniStudio-RunPod, κάνε μόνο το βήμα 2.

1. *(Μόνο αν δεν το έχεις)* GitHub → Settings → Developer settings → **Tokens (classic)** → token με μόνο **`read:packages`**.
   RunPod → **Settings → Container Registry Auth → + Add**: Name `ghcr`, Username `ndparissos`, Password το token.
2. RunPod → **Templates → + New Template**:
   - Container Image: `ghcr.io/ndparissos/antilalos-runpod:latest`
   - Container Registry Credentials: `ghcr`
   - Container Disk: `20` GB
   - Volume Disk: `40` GB μόνο με RVC, `80` GB αν θα βάλεις και τις μηχανές zero-shot (Seed-VC, Vevo2, SoulX-Singer, MeanVC2). Volume Mount Path: `/workspace`
   - Expose HTTP Ports: `7870`
   - Environment Variables: **`ANTILALOS_PASSWORD`** = κωδικός με 10+ χαρακτήρες (**υποχρεωτικό**, γιατί το link του RunPod είναι δημόσιο)

## Κάθε φορά

1. **Pods → + Deploy** → κάρτα (για live αρκεί και μια RTX 3090/4090/A5000) → **Change Template** → Antilalos → Deploy.
2. Όταν γράψει **Running**: **Connect → HTTP Service [Port 7870]** → κωδικός.
3. Την πρώτη φορά κατεβαίνουν μόνα τους τα βασικά αρχεία (~400 MB) και μένουν στο `/workspace`.

Φωνές, μοντέλα και αποτελέσματα μένουν στο `/workspace/antilalos`. Με **Stop** μένουν, με **Terminate** σβήνονται
(εκτός αν χρησιμοποιείς Network Volume). Μεγάλα αρχεία (π.χ. `.index` 500 MB) ανεβαίνουν κανονικά, σε κομμάτια.

## Μηχανές zero-shot

Από τη σελίδα **Μηχανές** εγκαθιστάς Seed-VC, Vevo2, SoulX-Singer και MeanVC2. Μπαίνουν στο `/workspace/antilalos/engines`,
οπότε μένουν και στο επόμενο pod (με Stop ή Network Volume). Η πρώτη εγκατάσταση κάθε μηχανής παίρνει 5–10 λεπτά.

## Live στο RunPod

Το μικρόφωνο του browser στέλνει τον ήχο στο pod μέσω WebSocket. Το pod τον μετατρέπει στην κάρτα και σου τον
γυρίζει στα ηχεία, στα ακουστικά ή σε VB-Cable (επιλογή «Έξοδος», σε Chrome/Edge).
- Η καθυστέρηση είναι αυτή του τοπικού συν το ping προς το datacenter, συνήθως +50–150 ms. Διάλεξε datacenter
  στην Ευρώπη (π.χ. EU-RO, EU-SE, EU-CZ) για το μικρότερο ping. Η εφαρμογή δείχνει ζωντανά από τι αποτελείται η καθυστέρηση.
- Ο browser δίνει μικρόφωνο μόνο σε https: άνοιγε πάντα από το link του RunPod (`https://…proxy.runpod.net`).
- Οι «Συσκευές ήχου Windows» δεν υπάρχουν εδώ, γιατί το pod δεν έχει ηχεία ή μικρόφωνο.
- Live γίνεται με φωνή RVC ή με δείγμα φωνής μέσω Seed-VC (καλύτερη ομοιότητα) ή MeanVC2 (η πιο μικρή καθυστέρηση).
  Σε κάρτα σαν τη 4090 το Seed-VC δουλεύει άνετα με 10 βήματα.

Τι άλλαξε σε κάθε έκδοση: **CHANGELOG.md**.

## YouTube

Σε Μετατροπή, Διαχωρισμό, δείγματα και dataset μπορείς να βάλεις link από YouTube αντί για αρχείο.
Το YouTube συχνά ζητά «επιβεβαίωσε ότι δεν είσαι bot» από servers όπως το RunPod: τότε ανέβασε
`cookies.txt` από τον browser σου στις Ρυθμίσεις → YouTube (με την επέκταση «Get cookies.txt LOCALLY»).
Τα cookies μένουν στο `/workspace/antilalos`.
