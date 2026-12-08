#include "coordination.hpp"
#include <cmath>
#include <iostream>
#include <stdexcept>

using namespace coordipose;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

int main() {
    // Three tetrahedral ligands below Zn leave +z available. No docked ligand supplied.
    const std::vector<Vector> occupied = {{0.942809,0,-0.333333},
        {-0.471405,0.816497,-0.333333},{-0.471405,-0.816497,-0.333333}};
    const Site site = infer_site(occupied);
    require(site.directed && site.axis.z > 0.999, "infer tetrahedral vacancy");
    const Site ambiguous = infer_site({{1,0,0},{-1,0,0},{0,1,0}});
    require(!ambiguous.directed, "reject incompatible geometry");
    require(evaluate(site,Donor::sulfonamidate,{0,0,2.08},true).energy < evaluate(site,Donor::nitrogen,{0,0,2.08},true).energy - 1.0, "anionic sulfonamidate preference");
    for (auto kind : {Donor::oxygen, Donor::nitrogen, Donor::sulfur, Donor::sulfonamidate}) {
        const double optimum = ideal_distance(kind);
        const Vector open{0,0,optimum}, opposite{0,0,-optimum};
        const auto radial = evaluate(site, kind, open, false);
        require(std::abs(radial.energy-evaluate(site, kind, opposite, false).energy)<1e-8,
                "radial rotation invariance");
        require(evaluate(site, kind, open, true).energy <
                evaluate(site, kind, opposite, true).energy-1.0, "direction selects vacancy");
        require(std::abs(radial.energy-evaluate(ambiguous, kind, open, true).energy)<1e-8,
                "ambiguous vacancy uses radial");
        require(evaluate(site, kind, {0,0,0}, true).energy > 5, "overlap repulsion");
        for (const Vector p : {Vector{.2,.1,2.22}, Vector{.75,-.1,1.54}, Vector{1.92,.6,.15}}) {
            for (const bool use_direction : {false,true}) {
                const auto result = evaluate(site, kind, p, use_direction);
                for (int i=0; i<3; i++) {
                    Vector plus=p, minus=p;
                    plus[i] += 1e-5; minus[i] -= 1e-5;
                    const double finite=(evaluate(site,kind,plus,use_direction).energy -
                                         evaluate(site,kind,minus,use_direction).energy)/2e-5;
                    require(std::abs(finite-result.gradient[i])<1e-5, "analytic gradient");
                }
            }
        }
    }
    std::cout << "CoordiPose native potential tests passed\n";
}
