#pragma once
#include <vector>
typedef struct {
    double x, y;
} Point;

struct Shape {
    virtual double area() const = 0;
    virtual ~Shape() {}
};

class Polygon : public Shape {
public:
    Polygon(std::vector<Point> pts);
    double area() const override;
    Point centroid() const;
private:
    std::vector<Point> pts_;
    int count = 0;
    void (*on_change)(int);
};
