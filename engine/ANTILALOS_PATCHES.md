# Αλλαγές του Αντίλαλου στον κώδικα του Applio

- `rvc/train/train.py`: διαβάζει το env `ANTILALOS_TRAIN_EXTRA` (JSON) για τις προχωρημένες ρυθμίσεις της
  σελίδας «Εκπαίδευση» (learning rate, lr decay, c_mel, c_kl, seed, log interval, betas, συντελεστές LR
  G/D, βήματα D ανά G, multi-scale mel loss, bf16 AdamW, randomized, precision) και προσθέτει
  ανίχνευση υπερεκπαίδευσης (`overtrain_epochs`): σταματά όταν το χαμηλότερο loss δεν βελτιώνεται για N epochs.
