#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <vector>

namespace coordipose {

struct Vector {
    double x=0, y=0, z=0;
    double& operator[](std::size_t i) { return i==0 ? x : (i==1 ? y : z); }
    double operator[](std::size_t i) const { return i==0 ? x : (i==1 ? y : z); }
};

inline double dot(Vector a, Vector b) { return a.x*b.x + a.y*b.y + a.z*b.z; }
inline Vector scaled(Vector a, double s) { return {s*a.x, s*a.y, s*a.z}; }
inline Vector add(Vector a, Vector b) { return {a.x+b.x, a.y+b.y, a.z+b.z}; }

struct Site { bool directed=false; Vector axis; };
enum class Donor { oxygen, nitrogen, sulfur, sulfonamidate, none };
struct Evaluation { double energy; Vector gradient; };

// In an ideal tetrahedron the four unit vectors sum to zero. Apply this
// estimator only to three nondegenerate receptor donors in compatible geometry.
inline Site infer_site(const std::vector<Vector>& occupied) {
    if (occupied.size()!=3) return {};
    Vector directions[3], sum;
    for (std::size_t i=0; i<3; ++i) {
        const double length=std::sqrt(dot(occupied[i],occupied[i]));
        if (length<1e-6) return {};
        directions[i]=scaled(occupied[i],1.0/length);
        for (std::size_t j=0; j<i; ++j) {
            const double cosine=dot(directions[i],directions[j]);
            if (cosine < -0.85 || cosine > 0.15) return {};
        }
        sum=add(sum,directions[i]);
    }
    const double norm=std::sqrt(dot(sum,sum));
    if (norm<0.45 || norm>1.60) return {};
    return {true,scaled(sum,-1.0/norm)};
}

// Zn(II) pilot priors in angstroms. The Gaussian depth and width are model
// parameters, not measured binding energies. See README for applicability.
inline double ideal_distance(Donor d) {
    if (d==Donor::sulfur) return 2.32;
    return d==Donor::oxygen ? 2.05 : 2.08;
}

inline Evaluation evaluate(const Site& site, Donor donor, Vector displacement, bool directional) {
    constexpr double width=0.42, stiffness=16.0, concentration=3.0;
    const double depth=donor==Donor::sulfonamidate ? 5.2 : 3.2;
    const double r=std::sqrt(dot(displacement,displacement)+1e-10);
    const double delta=r-ideal_distance(donor);
    const double shell=std::exp(-0.5*delta*delta/(width*width));
    const Vector unit=scaled(displacement,1.0/r);
    double angular=1.0;
    Vector angular_gradient;
    if (directional && site.directed) {
        const double cosine=dot(unit,site.axis);
        const double lobe=std::exp(concentration*(cosine-1.0));
        angular=0.30+0.70*lobe;
        angular_gradient=scaled(add(site.axis,scaled(unit,-cosine)),
                                0.70*concentration*lobe/r);
    }
    const double well=-depth*shell;
    const double overlap=std::min(0.0,delta+0.16);
    const double radial_derivative=-well*delta*angular/(width*width)+2.0*stiffness*overlap;
    return {well*angular+stiffness*overlap*overlap,
            add(scaled(unit,radial_derivative),scaled(angular_gradient,well))};
}
}
