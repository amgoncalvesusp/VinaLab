#pragma once

#include <iostream>
#include "atom.h"
#include "coordination.hpp"

namespace coordipose {

enum class Mode { disabled, radial, directional };

inline Donor donor_type(sz xs) {
    switch (xs) {
        case XS_TYPE_N_A: case XS_TYPE_N_DA: return Donor::nitrogen;
        case XS_TYPE_O_A: case XS_TYPE_O_DA: return Donor::oxygen;
        case XS_TYPE_S_A: return Donor::sulfur;
        case XS_TYPE_N_SULF: return Donor::sulfonamidate;
        default: return Donor::none;
    }
}

// Cache by rigid atom index. Coordinates, donor identities and axes are derived
// exclusively from the prepared receptor and stay immutable during docking.
class Field {
    Mode mode=Mode::disabled;
    std::vector<Site> sites;

public:
    void prepare(const atomv& atoms, Mode selected, int verbosity) {
        mode=selected;
        if (mode==Mode::disabled) return;
        sz zinc=0, cobalt=0;
        sites.resize(atoms.size());
        for (sz i=0; i<atoms.size(); ++i) {
            if (atoms[i].ad!=AD_TYPE_Zn && atoms[i].ad!=AD_TYPE_Co) continue;
            zinc += atoms[i].ad == AD_TYPE_Zn;
            cobalt += atoms[i].ad == AD_TYPE_Co;
            std::vector<Vector> occupied;
            for (const atom& neighbor : atoms) {
                if (neighbor.el!=EL_TYPE_N && neighbor.el!=EL_TYPE_O && neighbor.el!=EL_TYPE_S)
                    continue;
                const vec delta=neighbor.coords-atoms[i].coords;
                const double cutoff=neighbor.el==EL_TYPE_S ? 2.75 : 2.55;
                const double r2=sqr(delta);
                if (r2>1.5*1.5 && r2<=cutoff*cutoff) occupied.push_back({delta[0],delta[1],delta[2]});
            }
            sites[i]=infer_site(occupied);
            if (verbosity > 0) {
                const Site& site=sites[i];
                const char* outcome=mode==Mode::directional && site.directed ? "directional" :
                    (atoms[i].ad==AD_TYPE_Zn || site.directed ? "radial" : "vinardo");
                const vec& center=atoms[i].coords;
                std::cout << "CoordiPose site index=" << i << " metal=" << (atoms[i].ad==AD_TYPE_Zn ? "Zn" : "Co")
                          << " center=" << center[0] << "," << center[1] << "," << center[2]
                          << " receptor_donors=" << occupied.size() << " term=" << outcome
                          << " axis=" << site.axis.x << "," << site.axis.y << "," << site.axis.z << "\n";
            }
        }
        if (verbosity > 0)
            std::cout << "CoordiPose receptor site counts: Zn=" << zinc << " Co=" << cobalt << "\n";
    }

    bool replaces(sz index, const atom& receptor, sz ligand_xs) const {
        return mode!=Mode::disabled && (receptor.ad==AD_TYPE_Zn || (receptor.ad==AD_TYPE_Co && sites[index].directed)) && donor_type(ligand_xs)!=Donor::none;
    }

    Evaluation pair(sz receptor_index, sz ligand_xs, const vec& delta) const {
        return evaluate(sites[receptor_index],donor_type(ligand_xs),{delta[0],delta[1],delta[2]},
                        mode==Mode::directional);
    }
};
}
