# VinaLab Light 1.2.0

## Docking and receptor preparation

The Windows and Linux packages include CoordiPose D2 for rigid-receptor docking. Directional and radial scoring use separate searches. The results table and spreadsheet exports record the treatment the engine reported for receptor Zn and Co sites. These scores rank poses within each scoring model.

Neutral trigonal arylboronic acids can be prepared from a chemical graph and exported with the docked coordinates. The PDB2PQR/PROPKA companion provides optional pH-dependent protein protonation. Check the prepared structure and the selected donors before docking.

## Downloads

- Windows x64 setup installer and portable ZIP
- Ubuntu x64 Debian package and Linux x64 portable tarball
- [CoordiPose native D2 package](https://github.com/amgoncalvesusp/VinaLab/tree/v1.2.0/coordipose/standalone) for independent Windows/Linux CLI docking (`CoordiPose-standalone-1.2.0.zip`)
- [Experimental heme Fe-N profile](https://github.com/amgoncalvesusp/VinaLab/tree/v1.2.0/coordipose/standalone/heme) for separate rescoring (`CoordiPose-heme-1.2.0.zip`)
- [GOLD interoperability kit](https://github.com/amgoncalvesusp/VinaLab/tree/v1.2.0/coordipose/gold) for licensed GOLD docking followed by fixed-pose rescoring with native CoordiPose D2 (`CoordiPose-GOLD-1.2.0.zip`)

The SHA-256 manifests identify each release asset. CoordiPose documentation accompanies the standalone distribution. The research-stage heme calibration described in the development studies is separate from the D2 scoring modes.
