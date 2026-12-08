package main

import (
	"fmt"
	"net/http"
)

type Config struct {
	Port    int    `json:"port"`
	Host    string
	Handler *Router
}

type Router struct {
	routes map[string]http.HandlerFunc
	Logger
}

type Logger interface {
	Log(msg string) error
}

func NewRouter() *Router {
	return &Router{routes: map[string]http.HandlerFunc{}}
}

func (r *Router) Handle(path string, h http.HandlerFunc) {
	r.routes[path] = h
	r.log("added " + path)
}

func (r *Router) log(msg string) {
	fmt.Println(msg)
}

func main() {
	cfg := Config{Port: 8080}
	r := NewRouter()
	r.Handle("/", func(w http.ResponseWriter, req *http.Request) {
		fmt.Fprint(w, "hi")
	})
	start(cfg)
}

func start(c Config) (int, error) {
	return c.Port, nil
}
