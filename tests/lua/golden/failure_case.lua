return {
    ["$$ref"] = "literal reserved key",
    ["cycle"] = { ["$ref"] = {} },
    ["deep"] = {
        ["one"] = {
            ["two"] = {
                ["three"] = {
                    ["four"] = {
                        ["five"] = {
                            ["six"] = {
                                ["seven"] = {
                                    ["eight"] = { ["$truncated"] = true },
                                },
                            },
                        },
                    },
                },
            },
        },
    },
    ["first"] = {
        ["label"] = "shared",
    },
    ["flags"] = {
        [1] = true,
        [2] = false,
    },
    ["fn"] = function(a, b) end,
    ["hole"] = {
        [1] = 1,
        [2] = 2,
        [4] = 4,
    },
    ["inf"] = 1/0,
    ["nan"] = 0/0,
    ["neg"] = -1/0,
    ["second"] = { ["$ref"] = {"first"} },
}
