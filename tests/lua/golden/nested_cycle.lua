return {
    ["$$ref"] = "reserved key that must be escaped",
    ["alpha"] = 1,
    ["flag"] = true,
    ["inf"] = 1/0,
    ["left"] = {
        ["label"] = "shared",
        ["n"] = 7,
    },
    ["list"] = {
        [1] = 1,
        [2] = 2,
        [3] = 3,
    },
    ["nan"] = 0/0,
    ["neg"] = -1/0,
    ["right"] = { ["$ref"] = {"left"} },
    ["root"] = {
        ["child"] = {
            ["leaf"] = "bottom",
        },
    },
    ["self"] = { ["$ref"] = {} },
}
