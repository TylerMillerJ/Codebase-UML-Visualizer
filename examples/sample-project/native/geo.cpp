#include "geo.h"
// a comment with foo(bar) {
static double cross(Point a, Point b) { return a.x * b.y - a.y * b.x; }

Polygon::Polygon(std::vector<Point> pts) : pts_(pts), count(pts.size()) {
    normalize(pts_);
}

double Polygon::area() const {
    double s = 0;
    for (size_t i = 0; i < pts_.size(); i++) {
        s += cross(pts_[i], pts_[(i + 1) % pts_.size()]);
    }
    return s / 2;
}

Point Polygon::centroid() const {
    Point p{0, 0};
    if (area() == 0) { return p; }
    return p;
}

void normalize(std::vector<Point>& v) { }

int main(int argc, char** argv) {
    Polygon poly({{0,0},{1,0},{1,1}});
    printf("%f\n", poly.area());
    auto f = [](int x) { return cross({0,0},{1,1}); };
    return 0;
}
